"""Source-bound access differences retained as explicit unresolved claims.

Review records never verify a relation, raise a claim level, or suppress a
new difference. They bind one exact difference and the normalized L0 digest.
"""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any

import tomlkit

from kb import evidence_ref, fingerprint, graph, l0graph, lock, match, repo, store
from kb.model import Issue, Model, Symbol

if TYPE_CHECKING:
    from collections.abc import Callable, Generator, Mapping

CACHE = repo.STATE / "cache" / "match"
PACKAGE = Path(__file__).resolve().parent
SOURCES = (
    "reconciliation.py",
    "l0graph.py",
    "bitmasks.py",
    "derive.py",
    "sites.py",
    "_sites_ledger.py",
    "sh2.py",
    "_sh2_disasm.py",
    "values.py",
    "l0.py",
    "_l0_core.py",
    "_l0_check.py",
    "l0_store.py",
    "_l0_store_ranges.py",
    "_l0_store_refs.py",
    "repo.py",
)
_DEFAULT_L0_ROWS = l0graph.l0_rows


REVIEW_KEYS = {
    "kind",
    "subject",
    "layout",
    "claim_sha256",
    "l0",
    "detail",
    "sources",
    "state",
    "reason",
}


def valid_review(item: object) -> bool:
    if not isinstance(item, dict) or set(item) != REVIEW_KEYS:
        return False
    reason = item.get("reason")
    return bool(item.get("state") == "unresolved" and isinstance(reason, str) and reason.strip())


def digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), default=str
        ).encode()
    ).hexdigest()


def _access_cache_key(
    layout_id: str,
    spaces: tuple[tuple[str, tuple[int, int]], ...],
    source_digest: str,
) -> str:
    pairs = [
        ("layout", layout_id),
        ("l0_digest", source_digest),
        ("spaces", json.dumps(spaces, sort_keys=True, separators=(",", ":"))),
        ("reconcile_summary", "v2"),
    ]
    pairs.extend((name, fingerprint.blob((PACKAGE / name).read_bytes())) for name in SOURCES)
    return str(fingerprint.digest(pairs))


def _compute_accesses(
    layout: repo.Layout,
    spaces: tuple[tuple[str, tuple[int, int]], ...],
    root: Path,
) -> tuple[dict[tuple[str, str], tuple[str, ...]], dict[str, tuple[tuple[Any, ...], ...]]]:
    rows = l0graph.l0_rows(layout, dict(spaces), root)
    pair_modes: dict[tuple[str, str], set[str]] = defaultdict(set)
    loc_widths: dict[str, set[tuple[Any, ...]]] = defaultdict(set)
    accesses = rows["accesses"]
    assert isinstance(accesses, list)  # noqa: S101
    for row in accesses:
        src_fn, dst_loc = row["from"], row["to"]
        modes = pair_modes[(src_fn, dst_loc)]
        widths = loc_widths[dst_loc]
        for site in row["props"]["sites"]:
            mode = site["mode"]
            modes.add(mode)
            if mode in l0graph.RAM_ACCESS_MODES and type(site.get("width")) is int:
                widths.add((src_fn, site["site"], mode, site["width"]))
    return (
        {pair: tuple(sorted(modes)) for pair, modes in pair_modes.items() if modes},
        {loc: tuple(sorted(items)) for loc, items in loc_widths.items() if items},
    )


@lru_cache(maxsize=64)
def accesses(
    layout: repo.Layout,
    spaces: tuple[tuple[str, tuple[int, int]], ...],
    root: Path,
    source_digest: str,
) -> tuple[dict[tuple[str, str], tuple[Any, ...]], dict[str, tuple[Any, ...]]]:
    disk = l0graph.l0_rows is _DEFAULT_L0_ROWS
    if not disk:
        return _compute_accesses(layout, spaces, root)
    key = _access_cache_key(layout.id, spaces, source_digest)
    path = Path(root) / CACHE / f"{layout.id}.reconcile.pickle"
    cached = repo.load_cache(path, key)
    if cached is not None:
        return cached
    with lock.cache_lock(path):
        cached = repo.load_cache(path, key)
        if cached is not None:
            return cached
        result = _compute_accesses(layout, spaces, root)
        repo.save_cache(path, key, result)
        return result


def access_claims(model: Model) -> Generator[tuple[Symbol, Symbol, dict[str, Any]], None, None]:
    """Eligible declared accesses, including those reproduced by L0."""
    for link in model.links:
        if graph.L0_VERIFIED.get(link.type.upper()) is None:
            continue
        allowed = link.props.get("layouts")
        for layout in sorted(set(link.owner.symbols) & set(link.to.symbols)):
            if allowed and layout not in allowed:
                continue
            claim = {
                "owner": link.owner.key,
                "to": link.to.key,
                "type": link.type,
                "layout": layout,
                "slot": link.slot,
                "offset": link.offset,
                "roles": sorted(link.roles),
                "props": link.props,
                "evidence": link.evidence,
                "stated": sorted(link.stated),
                "sources": sorted(link.sources),
            }
            yield link.owner.symbols[layout], link.to.symbols[layout], claim


def claim_identity(claim: Mapping[str, Any]) -> tuple[Any, ...]:
    return tuple(claim[key] for key in ("owner", "to", "type", "layout", "slot", "offset"))


def difference_key(item: Mapping[str, Any]) -> tuple[str, str, str]:
    return str(item["kind"]), str(item["subject"]), str(item["claim_sha256"])


def _width_differences(
    model: Model,
    index: Callable[
        [str], tuple[dict[tuple[str, str], tuple[Any, ...]], dict[str, tuple[Any, ...]]]
    ],
    digests: dict[str, str],
) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = []
    for symbol in model.symbols.values():
        bits = symbol.value("width")
        if symbol.kind not in ("ram", "reg") or type(bits) is not int:
            continue
        if not repo.has_l0(model.layouts.get(symbol.layout)):
            continue
        raw_observed = index(symbol.layout)[1].get(symbol.key.location, ())
        if raw_observed and len(raw_observed[0]) == 4:
            observed = [item for item in raw_observed if item[3] * 8 > bits]
        else:
            observed = sorted(
                {
                    (function, site["site"], site["mode"], site["width"])
                    for function, site in raw_observed
                    if site["mode"] in l0graph.RAM_ACCESS_MODES
                    and type(site.get("width")) is int
                    and site["width"] * 8 > bits
                }
            )
        if observed:
            claim = {"symbol": symbol.key.key, "width": bits, "observed": observed}
            found.append(
                {
                    "kind": "width",
                    "subject": symbol.key.key,
                    "layout": symbol.layout,
                    "claim_sha256": digest(claim),
                    "l0": digests[symbol.layout],
                    "detail": (
                        f"{symbol.key.key}: declared {bits} bits; normalized L0 includes "
                        f"wider accesses of {sorted({item[3] * 8 for item in observed})} bits"
                    ),
                    "sources": sorted(symbol.sources),
                }
            )
    return found


def differences(model: Model) -> list[dict[str, Any]]:
    """Exact missing accesses and storage-width contradictions of the model."""
    indices: dict[
        str, tuple[dict[tuple[str, str], tuple[Any, ...]], dict[str, tuple[Any, ...]]]
    ] = {}
    digests: dict[str, str] = {}

    def index(
        layout: str,
    ) -> tuple[dict[tuple[str, str], tuple[Any, ...]], dict[str, tuple[Any, ...]]]:
        if layout not in indices:
            source_digest = str(match.l0_digest(layout, model.root))
            digests[layout] = source_digest
            indices[layout] = accesses(
                model.layouts[layout],
                tuple(sorted(model.spaces[model.layouts[layout].mcu].items())),
                model.root,
                source_digest,
            )
        return indices[layout]

    found: list[dict[str, Any]] = []
    for storage, function, claim in access_claims(model):
        layout = claim["layout"]
        if not repo.has_l0(model.layouts.get(layout)):
            continue
        modes = graph.L0_VERIFIED[claim["type"].upper()]
        actual = index(layout)[0].get((function.key.location, storage.key.location), ())
        if any((item if type(item) is str else item["mode"]) in modes for item in actual):
            continue
        found.append(
            {
                "kind": "access",
                "subject": storage.key.key,
                "layout": layout,
                "claim_sha256": digest(claim),
                "l0": digests[layout],
                "detail": (
                    f"{claim['type']} {storage.key.key} -> {function.key.key}: no matching "
                    "normalized L0 access; the original claim remains unresolved"
                ),
                "sources": claim["sources"],
            }
        )
    found.extend(_width_differences(model, index, digests))
    return sorted(found, key=lambda item: (item["kind"], item["subject"], item["claim_sha256"]))


def reviews(model: Model) -> list[dict[str, Any]]:
    """An exact unresolved inventory for the primary consolidated transfer."""
    return [
        {**item, "state": "unresolved", "reason": item["detail"]} for item in differences(model)
    ]


def _classify_rebase_record(  # noqa: PLR0913
    record: Mapping[str, Any],
    key: tuple[str, str, str],
    actual: Mapping[tuple[str, str, str], Mapping[str, Any]],
    subjects: set[tuple[str, str]],
    current_l0: str,
    *,
    reasons_reviewed: bool,
) -> str | None:
    candidate = actual.get(key)
    if candidate is None:
        return "changed" if key[:2] in subjects else "vanished"
    if any(record[name] != value for name, value in candidate.items() if name != "l0"):
        return "binding-changed"
    if record["l0"] == current_l0:
        return "already-current"
    if record["reason"] != record["detail"] and not reasons_reviewed:
        return "reason-review-required"
    return None


def _validate_rebase_export_args(
    model: Model,
    layout: str,
    from_l0: object,
    *,
    reasons_reviewed: object,
) -> tuple[dict[str, Any], tomlkit.TOMLDocument, Any]:
    if layout not in model.layouts:
        raise repo.KbError(f"unknown layout {layout!r}", code=5)
    if (
        not isinstance(from_l0, str)
        or len(from_l0) != 16
        or any(char not in "0123456789abcdef" for char in from_l0)
    ):
        raise repo.KbError("from_l0 must be the previous 16-digit lowercase L0 digest", code=2)
    if type(reasons_reviewed) is not bool:
        raise repo.KbError("reasons_reviewed must be a boolean", code=2)
    configured = model.config.get("reconciliation", {})
    if not configured.get("enabled"):
        raise repo.KbError("source-bound reviews are not enabled", code=3)
    text = model.overlay.get(repo.OWNER_CONFIG)
    if text is None:
        text = (model.root / repo.OWNER_CONFIG).read_text(encoding="utf-8")
    document = tomlkit.parse(text)
    records = document["reconciliation"]["review"]
    if records.unwrap() != configured.get("review"):
        raise repo.KbError("the review owner differs from the compiled records", code=3)
    return configured, document, records


def _validate_rebase_entry(  # noqa: PLR0913, PLR0917
    index: int,
    record: object,
    layout: str,
    from_l0: str,
    current_l0: str,
    held: set[tuple[str, str, str]],
) -> tuple[str, str, str] | None:
    if not isinstance(record, dict):
        raise repo.KbError(f"malformed unresolved review at index {index}", code=3)
    if record.get("layout") != layout:
        return None
    if not valid_review(record):
        raise repo.KbError(f"{layout}: malformed unresolved review at index {index}", code=3)
    key = difference_key(record)
    if key in held:
        raise repo.KbError(f"{layout}: duplicate review {key}", code=3)
    held.add(key)
    if record["l0"] not in (from_l0, current_l0):
        raise repo.KbError(f"{layout}: {key} binds another L0 digest {record['l0']}", code=3)
    return key


def rebase_export(
    model: Model,
    layout: str,
    from_l0: str,
    *,
    reasons_reviewed: bool = False,
) -> tuple[str | None, list[str]]:
    """Plan only L0-binding changes for exact, still-unresolved differences.

    Custom reasons can describe code outside the difference key. Their explicit
    opt-in records an operator review, without validating that prose or adding
    evidence. Unmatched records stay unchanged and remain check failures.
    """
    configured, document, records = _validate_rebase_export_args(
        model, layout, from_l0, reasons_reviewed=reasons_reviewed
    )
    current_l0 = str(match.l0_digest(layout, model.root))
    actual = {difference_key(item): item for item in differences(model) if item["layout"] == layout}
    subjects = {(item["kind"], item["subject"]) for item in actual.values()}
    held: set[tuple[str, str, str]] = set()
    pending: list[int] = []
    lines: list[str] = []
    counts: dict[str, int] = defaultdict(int)
    for index, record in enumerate(configured["review"]):
        key = _validate_rebase_entry(index, record, layout, from_l0, current_l0, held)
        if key is None:
            continue
        status = _classify_rebase_record(
            record, key, actual, subjects, current_l0, reasons_reviewed=reasons_reviewed
        )
        if status == "already-current":
            counts[status] += 1
            continue
        if status is not None:
            counts[status] += 1
            lines.append(f"not rebased {key[0]} {key[1]} {key[2]}: {status}")
            if status == "reason-review-required":
                lines.append(f"  retained reason: {record['reason']}")
            continue
        pending.append(index)
        if record["reason"] != record["detail"]:
            lines.append(f"reviewed reason {key[0]} {key[1]} {key[2]}: {record['reason']}")
    for key in sorted(actual.keys() - held):
        counts["new"] += 1
        lines.append(f"not reviewed {key[0]} {key[1]} {key[2]}: new")
    counts["rebased"] = len(pending)
    for index in pending:
        records[index]["l0"] = current_l0
    summary = ", ".join(f"{name}={count}" for name, count in sorted(counts.items()))
    lines.insert(0, f"rebase reviews {layout}: {from_l0} -> {current_l0}; {summary}")
    return (tomlkit.dumps(document) if pending else None), lines


def _owner_config_text(before: Model) -> str | None:
    path = before.root / repo.OWNER_CONFIG
    if repo.OWNER_CONFIG in before.overlay:
        return before.overlay[repo.OWNER_CONFIG]
    if path.is_file():
        return path.read_text(encoding="utf-8")
    return None


def _is_exact_review(record: Mapping[str, Any], item: Mapping[str, Any] | None) -> bool:
    if item is None or set(record) != set(item) | {"state", "reason"}:
        return False
    reason = record.get("reason")
    return bool(
        record.get("state") == "unresolved"
        and isinstance(reason, str)
        and reason.strip()
        and all(record.get(name) == value for name, value in item.items())
    )


def _rebase_record(  # noqa: PLR0913, PLR0917
    record: object,
    original: Mapping[tuple[str, str, str], dict[str, Any]],
    current: Mapping[tuple[str, str, str], dict[str, Any]],
    claims: Mapping[tuple[str, str, str], dict[str, Any]],
    remaining: Mapping[tuple[Any, ...], list[dict[str, Any]]],
    paths: Mapping[str, str],
    renamed_claim: Callable[[dict[str, Any]], dict[str, Any]],
) -> tuple[object | None, bool]:
    if not isinstance(record, dict) or not all(
        key in record for key in ("kind", "subject", "claim_sha256")
    ):
        return record, False
    key = difference_key(record)
    item = original.get(key)
    if not _is_exact_review(record, item):
        return record, False
    assert item is not None  # noqa: S101
    expected = {**item, "sources": sorted(paths.get(src, src) for src in item["sources"])}
    claim = renamed_claim(claims[key]) if key in claims else None
    if claim is not None:
        held = remaining.get(claim_identity(claim), ())
        if len(held) == 1 and evidence_ref.archive_equivalent(claim, held[0]):
            claim = held[0]
        expected["claim_sha256"] = digest(claim)
    candidate = current.get(difference_key(expected))
    if candidate == expected:
        updated = {**record, **candidate}
        return updated, updated != record
    if claim is not None and claim_identity(claim) not in remaining:
        return None, True
    return record, False


def _build_renamed_claim(
    renames: Mapping[str, str],
    owners: Mapping[str, Any],
    paths: Mapping[str, str],
) -> Callable[[dict[str, Any]], dict[str, Any]]:
    from kb import write  # noqa: PLC0415

    def final(key: str) -> str:
        while key in renames:
            key = renames[key]
        return key

    def renamed_claim(claim: dict[str, Any]) -> dict[str, Any]:
        # Each meaning of the base names its final meaning at once, also
        # through a meaning that the change starts and passes on; such a
        # meaning states no claim of the base.
        for old in renames:
            owner = owners.get(old)
            if owner is None:
                continue
            aliases = {owner.name, *(symbol.generated for symbol in owner.symbols.values())} - {
                None
            }
            claim, _ = write.renamed(claim, aliases, owner.kind, final(old).split("/")[0])
        return {**claim, "sources": sorted(paths.get(item, item) for item in claim["sources"])}

    return renamed_claim


def rebase(before: Model, after: Model, renames: Mapping[str, str]) -> str | None:
    """Rebind renamed claims or passive archive refs; withdraw deleted accesses.

    `renames` maps each meaning key that leaves the change, by a merge or a
    rename, to the key that takes its place, so a claim follows its chain of
    merges and renames to the final meaning.
    New differences and changed conditions, evidence contents, widths or L0
    never gain a review. Every retained record keeps its state and reason.
    """
    configured = before.config.get("reconciliation", {})
    if not configured.get("enabled"):
        return None
    text = _owner_config_text(before)
    if text is None:
        return None
    original = {difference_key(item): item for item in differences(before)}
    current = {difference_key(item): item for item in differences(after)}
    claims = {
        ("access", storage.key.key, digest(claim)): claim
        for storage, _, claim in access_claims(before)
    }
    remaining: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for _, _, claim in access_claims(after):
        remaining[claim_identity(claim)].append(claim)
    owners = {meaning.key: meaning for meaning in before.meanings}

    def final(key: str) -> str:
        while key in renames:
            key = renames[key]
        return key

    paths = {
        store.path_of(old.split("/")[1], old.split("/")[0]).as_posix(): store.path_of(
            final(old).split("/")[1], final(old).split("/")[0]
        ).as_posix()
        for old in renames
    }
    renamed_claim = _build_renamed_claim(renames, owners, paths)
    found: list[Any] = []
    changed = False
    for record in configured.get("review", ()):
        updated, did_change = _rebase_record(
            record, original, current, claims, remaining, paths, renamed_claim
        )
        if updated is not None:
            found.append(updated)
        changed |= did_change
    if not changed:
        return None
    document = tomlkit.parse(text)
    reconciliation_table: Any = document["reconciliation"]
    reconciliation_table["review"] = found
    return str(tomlkit.dumps(document))


def check(model: Model) -> list[Issue]:
    configured = model.config.get("reconciliation", {})
    if not configured.get("enabled"):
        return []
    actual = {
        (item["kind"], item["subject"], item["claim_sha256"]): item for item in differences(model)
    }
    held: dict[tuple[str, str, str], dict[str, Any]] = {}
    issues: list[Issue] = []
    for item in configured.get("review", ()):
        if not valid_review(item):
            issues.append(
                Issue(
                    "code",
                    repo.OWNER_CONFIG.as_posix(),
                    "review",
                    "an exception needs exact source binding and an unresolved reason",
                )
            )
            continue
        key = (str(item["kind"]), str(item["subject"]), str(item["claim_sha256"]))
        if key in held:
            issues.append(
                Issue(
                    "code",
                    repo.OWNER_CONFIG.as_posix(),
                    str(item["subject"]),
                    "duplicate source-bound review",
                )
            )
        held[key] = item
    for key, item in actual.items():
        record = held.get(key)
        if record is None:
            issues.append(Issue("code", ";".join(item["sources"]), item["subject"], item["detail"]))
        elif any(record.get(name) != value for name, value in item.items()):
            issues.append(
                Issue(
                    "code",
                    repo.OWNER_CONFIG.as_posix(),
                    item["subject"],
                    "the unresolved review differs from its current claim or L0",
                )
            )
    issues.extend(
        Issue(
            "code",
            repo.OWNER_CONFIG.as_posix(),
            key[1],
            "the source-bound difference no longer reproduces",
        )
        for key in held.keys() - actual.keys()
    )
    return issues
