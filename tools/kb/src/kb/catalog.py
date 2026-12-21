"""Source-bound parity features, with explicit unresolved ECU requirements."""

from __future__ import annotations

import csv
import hashlib
import json
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from kb import repo, store, write
from kb.answer import DETAIL, FACTS, IDENTITY, Answer
from kb.model import Entity, Issue, Model, Target
from kb.repo import KbError

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

PATH = Path("refs/vendor/catalog.csv")
COLUMNS = (
    "vendor",
    "doc",
    "section",
    "group",
    "name",
    "dims",
    "axis_x",
    "axis_y",
    "output",
    "origin",
    "level",
    "concept",
    "source",
    "note",
)
IDENTITY_KEYS = ("vendor", "doc", "section", "group", "name")
DEFAULT_TARGET_NOTE = "ECU requirements and behavior evidence are unresolved."


class _FeatureReport(TypedDict):
    feature: str
    title: str
    acceptance: str
    specs: list[str]
    vendor: list[str]
    entries: int
    requirements_state: str
    requires: list[str]
    targets: dict[str, str]


def is_default_planned(entry: object) -> bool:
    """Whether a stored target table repeats the implicit L0 planned default."""
    if not isinstance(entry, dict) or entry.get("status") != "planned":
        return False
    if not set(entry) <= {"layout", "status", "note"}:
        return False
    note = entry.get("note")
    return note is None or note in ("", DEFAULT_TARGET_NOTE, [], [""], [DEFAULT_TARGET_NOTE])


def _is_default_planned_target(target: Target) -> bool:
    """Whether a compiled Target repeats the implicit L0 planned default."""
    if target.status != "planned":
        return False
    if not set(target.props) <= {"note"}:
        return False
    note = target.props.get("note")
    return note is None or note in ("", DEFAULT_TARGET_NOTE, [], [""], [DEFAULT_TARGET_NOTE])


def exact(row: Mapping[str, object]) -> str:
    return json.dumps(row, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def rows(root: Path = repo.ROOT) -> list[dict[str, str]]:
    with (root / PATH).open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if tuple(reader.fieldnames or ()) != COLUMNS:
            raise KbError(f"{PATH}: unexpected catalog columns", code=3)
        found = list(reader)
    if any(
        set(row) != set(COLUMNS) or any(not isinstance(value, str) for value in row.values())
        for row in found
    ):
        raise KbError(f"{PATH}: malformed catalog row", code=3)
    return [{str(key): str(value) for key, value in row.items()} for row in found]


def documents(
    inventory: Sequence[Mapping[str, str]],
    layouts: Sequence[str] = (),
) -> dict[str, dict[str, object]]:
    """Group only declared concepts; unrelated rows retain separate identities."""
    del layouts
    groups: defaultdict[str, list[tuple[Mapping[str, str], dict[str, object]]]] = defaultdict(list)
    identities: set[str] = set()
    for order, row in enumerate(inventory):
        identity = exact({key: row[key] for key in IDENTITY_KEYS})
        if identity in identities:
            raise KbError("catalog contains duplicate entry identities", code=3)
        identities.add(identity)
        concept = row["concept"]
        slug = "parity_" + (concept.replace("-", "_") if concept else digest(identity)[:16])
        if not re.fullmatch(r"[a-z][a-z0-9]*(_[a-z0-9]+)*", slug) or len(slug) > 48:
            raise KbError(f"catalog concept has no valid feature slug: {concept!r}", code=3)
        if groups[slug] and groups[slug][0][0]["concept"] != concept:
            raise KbError(f"distinct catalog concepts collide at {slug}", code=3)
        original = exact(row)
        groups[slug].append(
            (
                row,
                {
                    "order": order,
                    "source": PATH.as_posix(),
                    "sha256": digest(original),
                    "original": original,
                },
            )
        )
    output: dict[str, dict[str, object]] = {}
    for slug, entries in sorted(groups.items()):
        row = entries[0][0]
        title = row["concept"].replace("-", " ").capitalize() if row["concept"] else row["name"]
        output[slug] = {
            "title": title,
            "summary": "Competitor inventory: "
            + "; ".join(entry["name"] for entry, _ in entries)
            + ".",
            "acceptance": (
                "Every listed catalog item has explicit ECU meaning bindings and a reviewed "
                "mechanism. Bench or vehicle observations reproduce its documented behavior, "
                "including the named input axes and output quantities where the source states them."
            ),
            "requirements_state": "unresolved",
            "vendor": sorted({entry["vendor"] for entry, _ in entries}),
            "catalog": [marker for _, marker in entries],
        }
    return output


def plan(
    model: Model,
    root: Path = repo.ROOT,
    *,
    layout: str | None = None,
) -> dict[Path, str | None]:
    """Prepare catalog features; L0 layouts are planned by default."""
    if layout is not None:
        return {}
    change = write.Change(model, write.model_resolver(model), root)
    for slug, expected in documents(rows(root)).items():
        path, document = change.designed("feature", slug)
        if document:
            if document.get("catalog") != expected["catalog"]:
                raise KbError(
                    f"{path}: catalog identity changes need an explicit owner edit", code=3
                )
        else:
            document.update(expected)
    return {
        Path(path): (text if isinstance(text, str) else None)
        for path, text in change.texts().items()
    }


@dataclass(frozen=True)
class _CheckContext:
    model: Model
    l0_layouts: list[str]
    inventory: Sequence[Mapping[str, str]]
    selected: dict[int, str]


def _check_markers(
    markers: object,
    path: str,
    subject: str,
    context: _CheckContext,
) -> list[Issue]:
    issues: list[Issue] = []
    if not isinstance(markers, list) or any(not isinstance(marker, dict) for marker in markers):
        issues.append(
            Issue("catalog", path, subject, "catalog must be an array of source selectors")
        )
        return issues
    for marker in markers:
        order = marker.get("order")
        if (
            type(order) is not int
            or not 0 <= order < len(context.inventory)
            or order in context.selected
        ):
            issues.append(
                Issue("catalog", path, subject, "catalog row selector is invalid or duplicated")
            )
            continue
        context.selected[order] = subject
        original = marker.get("original", "")
        if (
            marker.get("source") != PATH.as_posix()
            or not isinstance(original, str)
            or original != exact(context.inventory[order])
            or marker.get("sha256") != digest(original)
        ):
            issues.append(
                Issue(
                    "catalog", path, subject, f"catalog row {order} differs from its exact source"
                )
            )
    return issues


def _check_feature(slug: str, feature: Entity, context: _CheckContext) -> list[Issue]:
    issues: list[Issue] = []
    markers = feature.props.get("catalog")
    if markers is None:
        return issues
    path, subject = store.path_of("feature", slug).as_posix(), feature.key
    if not feature.props.get("acceptance") or not feature.props.get("vendor"):
        issues.append(
            Issue("catalog", path, subject, "catalog feature lacks acceptance or vendor products")
        )
    state = feature.props.get("requirements_state")
    if state not in ("unresolved", "bound"):
        issues.append(
            Issue(
                "catalog", path, subject, "catalog requirements_state must be unresolved or bound"
            )
        )
    requires = feature.refs.get("requires")
    if state == "bound" and (requires is None or not requires):
        issues.append(
            Issue(
                "catalog",
                path,
                subject,
                "bound catalog requirements need explicit ECU references",
            )
        )
    for target_layout in context.l0_layouts:
        target = context.model.targets.get((slug, target_layout))
        if target is not None and _is_default_planned_target(target):
            issues.append(
                Issue(
                    "catalog",
                    path,
                    subject,
                    f"omit default planned target on L0 layout {target_layout}",
                )
            )
    issues.extend(_check_markers(markers, path, subject, context))
    return issues


def check(
    model: Model,
    inventory: Sequence[Mapping[str, str]] | None = None,
) -> list[Issue]:
    """Every exact source row belongs to one feature; L0 targets default to planned."""
    active_inventory = rows(model.root) if inventory is None else inventory
    l0_layouts = sorted(name for name, info in model.layouts.items() if repo.has_l0(info))
    selected: dict[int, str] = {}
    context = _CheckContext(model, l0_layouts, active_inventory, selected)
    issues: list[Issue] = []
    for (kind, slug), feature in model.entities.items():
        if kind == "feature":
            issues.extend(_check_feature(slug, feature, context))
    missing = sorted(set(range(len(active_inventory))) - set(selected))
    if missing:
        issues.append(
            Issue(
                "catalog",
                PATH.as_posix(),
                "parity catalog",
                f"{len(missing)} source entries have no feature owner",
            )
        )
    return issues


def _target_status(model: Model, slug: str, *, is_catalog: bool, name: str) -> str:
    target = model.targets.get((slug, name))
    if target is not None:
        return str(target.status)
    if is_catalog and repo.has_l0(model.layouts.get(name)):
        return "planned"
    return "no target"


def report(model: Model, layout: str | None = None) -> Answer:
    """Catalog and project features, acceptance and explicit status on every layout."""
    if layout is not None and layout not in model.layouts:
        raise KbError(f"no layout {layout}", code=2)
    answer = Answer("kb gaps --catalog --json")
    features: list[_FeatureReport] = []
    for (kind, slug), entity in sorted(model.entities.items()):
        if kind != "feature":
            continue
        props = entity.props
        is_catalog = bool(props.get("catalog"))
        selected_layouts = [name for name in model.layouts if layout is None or layout == name]
        raw_specs = props.get("specs", [])
        raw_vendor = props.get("vendor", [])
        raw_catalog = props.get("catalog", [])
        features.append(
            {
                "feature": entity.key,
                "title": str(props.get("title", slug)),
                "acceptance": str(props.get("acceptance", "")),
                "specs": [str(item) for item in raw_specs] if isinstance(raw_specs, list) else [],
                "vendor": [str(item) for item in raw_vendor]
                if isinstance(raw_vendor, list)
                else [],
                "entries": len(raw_catalog) if isinstance(raw_catalog, list) else 0,
                "requirements_state": str(props.get("requirements_state", "project")),
                "requires": sorted(str(ref) for ref in entity.refs.get("requires", [])),
                "targets": {
                    name: _target_status(model, slug, is_catalog=is_catalog, name=name)
                    for name in selected_layouts
                },
            }
        )
    answer.section(
        None,
        IDENTITY,
        [
            (
                f"Parity catalog: {len(features)} features; "
                f"{sum(item['entries'] for item in features)} competitor entries"
            )
        ],
    )
    for feature in features:
        targets = ", ".join(f"{name} {state}" for name, state in feature["targets"].items())
        answer.section(
            None,
            FACTS,
            [f"{feature['feature']}: {targets}; requirements {feature['requirements_state']}"],
        )
        answer.section(
            None, DETAIL, [f"  acceptance: {feature['acceptance'] or ', '.join(feature['specs'])}"]
        )
    answer.data = {
        "features": features,
        "unresolved_requirements": sum(
            item["requirements_state"] == "unresolved" for item in features
        ),
    }
    return answer
