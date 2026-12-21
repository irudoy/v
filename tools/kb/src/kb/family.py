"""Primary family onboarding with comment-preserving TOML and stock gates."""

from __future__ import annotations

import difflib
import hashlib
import re
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import tomlkit

from kb import compile as kb_compile
from kb import graph, l0, lock, publication, repo, store, vocab, write
from kb.adapters import interp
from kb.repo import KbError, Layout

if TYPE_CHECKING:
    from collections.abc import Callable, Mapping, Sequence

    from kb.model import Model

REPORT = re.compile(r"(?P<source>[A-Z0-9]+)-(?P<target>[A-Z0-9]+)\.census-correspondence\.csv")
IDENTIFIER = re.compile(r"[a-z][a-z0-9_]{2,63}")
LAYOUT = re.compile(r"[0-9a-z]{2,8}")


@dataclass(frozen=True)
class _ApplyRequest:
    operation: str
    family_id: str
    image: str
    layout: str | None
    report: Path | str
    metadata: Mapping[str, object] | None
    root: Path
    dry_run: bool
    batch: Path | None
    log: Callable[..., object]


@dataclass(frozen=True)
class _FamilyMutation:
    operation: str
    family_id: str
    image: str
    layout: str | None
    evidence: str
    metadata: Mapping[str, object] | None


def _add_new_family(families: dict[str, object], mutation: _FamilyMutation) -> None:
    if mutation.layout is None:
        raise KbError("a new family needs a layout id", code=2)
    if mutation.family_id in families:
        raise KbError(f"family {mutation.family_id} exists", code=3)
    if mutation.metadata is None:
        raise KbError("new family needs explicit MCU and identity metadata", code=2)
    row = tomlkit.table()
    row.update(
        {
            **mutation.metadata,
            "members": [mutation.image],
            "canonical": mutation.image,
            "same_address_inheritance": mutation.metadata["kind"] == "exact-code",
            "layouts": {mutation.layout: mutation.image},
            "evidence": mutation.evidence,
        }
    )
    families[mutation.family_id] = row


def _append_family_member(families: dict[str, object], mutation: _FamilyMutation) -> None:
    if mutation.family_id not in families:
        raise KbError(f"no family {mutation.family_id}", code=5)
    row = families[mutation.family_id]
    if not isinstance(row, dict):
        raise KbError(f"family {mutation.family_id} must be a table", code=3)
    row["members"].append(mutation.image)
    if row["same_address_inheritance"]:
        if mutation.layout is not None:
            raise KbError("exact-code inheritance keeps the existing layout", code=2)
    else:
        if mutation.layout is None:
            raise KbError("a non-inheriting family needs a new layout", code=2)
        row["layouts"][mutation.layout] = mutation.image
    row["evidence"] = str(row["evidence"]) + " " + mutation.evidence


def prepared(  # noqa: PLR0913
    text: str,
    operation: str,
    *,
    image: str,
    layout: str | None,
    family_id: str,
    evidence: str,
    metadata: Mapping[str, object] | None = None,
) -> str:
    """Change only the selected family, preserving every unrelated TOML byte."""
    document = tomlkit.parse(text)
    before = tomllib.loads(text)
    if not IDENTIFIER.fullmatch(family_id):
        raise KbError("family id must be a stable lowercase identifier", code=2)
    families = document["family"]
    if not isinstance(families, dict):
        raise KbError("family section must be a table", code=3)
    occupied = {member for row in families.values() for member in row["members"]}
    if image in occupied:
        raise KbError(f"{image} already belongs to a family", code=3)
    mutation = _FamilyMutation(operation, family_id, image, layout, evidence, metadata)
    if operation == "new":
        _add_new_family(families, mutation)
    elif operation == "add":
        _append_family_member(families, mutation)
    else:
        raise KbError("family operation must be new or add", code=2)
    layouts = [key for row in families.values() for key in row["layouts"]]
    if any(not LAYOUT.fullmatch(key) or key in vocab.KINDS for key in layouts) or len(
        layouts
    ) != len(set(layouts)):
        raise KbError("layout ids must be valid, globally unique and disjoint from kinds", code=3)
    result = tomlkit.dumps(document)
    after = tomllib.loads(result)
    expected = {**before, "family": {**before["family"], family_id: after["family"][family_id]}}
    if after != expected:
        raise KbError("family writer changes unrelated facts", code=3)
    return result


def census(path: Path | str, image: str, root: Path = repo.ROOT) -> str:
    """Validate the declared stock-bound census through its tracked implementation."""
    from tools import census_homology  # noqa: PLC0415

    resolved = Path(path).resolve()
    if not resolved.is_relative_to(root / "defs") or not resolved.is_file():
        raise KbError("family census must be a declared report under defs/", code=2)
    identity = REPORT.fullmatch(resolved.name)
    if identity is None or identity["target"] != image:
        raise KbError("census filename does not bind the requested target image", code=3)
    registered = repo.images(root)
    source = identity["source"]
    if source == image or source not in registered or image not in registered:
        raise KbError("census needs distinct registered source and target images", code=3)
    images = (registered[source].path.read_bytes(), registered[image].path.read_bytes())
    for name, data in zip((source, image), images, strict=True):
        if hashlib.sha256(data).hexdigest() != registered[name].sha256:
            raise KbError(f"{name}: stock bytes differ from the image catalog", code=3)
    rows = census_homology.read_ledger(resolved)
    census_homology.validate_ledger(rows, source, image, images)
    return f"Census {resolved.relative_to(root).as_posix()} SHA-256 {repo.sha256_file(resolved)}."


def _validate(text: str, root: Path) -> None:
    from tools import rom_homology  # noqa: PLC0415

    path = root / repo.HOMOLOGY
    document = tomllib.loads(text)
    try:
        images = rom_homology.load_images(root / repo.CATALOG)
        rom_homology.validate_families(images, document["family"], path)
        rom_homology.validate_software_ids(images, document["family"], path)
        rom_homology.validate_relationships(
            document["family"], document.get("relationship", []), path
        )
    except rom_homology.HomologyError as error:
        raise KbError(str(error), code=3) from error


def draft(
    family_id: str,
    image: str,
    layout: str,
    metadata: Mapping[str, object],
    root: Path = repo.ROOT,
) -> str:
    """Render a new family for L0 preparation before a census exists."""
    original = (root / repo.HOMOLOGY).read_text(encoding="utf-8")
    text = prepared(
        original,
        "new",
        image=image,
        layout=layout,
        family_id=family_id,
        evidence="Proposed catalog identity and layout.",
        metadata=metadata,
    )
    _validate(text, root)
    return text


def draft_layout(layout_id: str, path: Path, root: Path = repo.ROOT) -> Layout:
    """Resolve one new layout without replacing the published family registry."""
    original = tomllib.loads((root / repo.HOMOLOGY).read_text(encoding="utf-8"))
    text = path.read_text(encoding="utf-8")
    try:
        document = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise KbError(f"{path}: {error}", code=2) from error
    existing = original["family"]
    families = document.get("family", {})
    if not isinstance(families, dict):
        raise KbError(f"{path}: family must be a table", code=3)
    new = set(families) - set(existing)
    if (
        len(new) != 1
        or {key: value for key, value in families.items() if key not in new} != existing
        or {**document, "family": existing} != original
    ):
        raise KbError(f"{path}: draft must add one family to the current registry", code=3)
    _validate(text, root)
    layout = repo.layouts(root, {repo.HOMOLOGY: text}).get(layout_id)
    if layout is None or layout.family not in new:
        raise KbError(f"{path}: draft does not introduce layout {layout_id!r}", code=3)
    return layout


def _initial_bindings(
    ops: Sequence[object],
    layout: Layout,
    model: Model,
    root: Path,
    report: Path | str,
) -> tuple[dict[Path, str | None], Model]:
    """Plan the first interpolation owners and check their generated census against L0."""
    from tools import census_homology  # noqa: PLC0415

    checked_ops: list[dict[str, object]] = []
    for op in ops:
        if isinstance(op, dict):
            if op.get("cmd") == "bind" and str(op.get("symbol")).startswith(f"{layout.id}:"):
                checked_ops.append(op)
                continue
            if (
                op.get("cmd") == "set"
                and op.get("layout") == layout.id
                and isinstance(op.get("keys"), dict)
                and set(op["keys"]) == {"interp"}
                and not op.get("unset")
            ):
                checked_ops.append(op)
                continue
        raise KbError(
            f"initial batch can bind symbols and set interpolation on {layout.id}", code=2
        )
    _, raw_texts, planned_model = write.plan(
        checked_ops, model, write.model_resolver(model), root, strict=True
    )
    planned_texts: dict[Path, str | None] = {
        Path(path): (content if isinstance(content, str) else None)
        for path, content in raw_texts.items()
    }
    registries = interp.render_registries(planned_model)
    names = [name for name, owner in interp.owners(planned_model).items() if owner == layout.id]
    if len(names) != 1:
        raise KbError(
            f"{layout.id}: the initial batch needs an owned interpolation registry", code=3
        )
    (name,) = names
    text = registries[name]
    with tempfile.TemporaryDirectory(prefix="kb-family-census-") as scratch:
        proposed = Path(scratch) / Path(name).name
        proposed.write_text(text, encoding="utf-8", newline="")
        plan = l0.census(layout.id, root, proposed)
        _check_layout(layout, root, census_plan=plan)
        export = root / repo.L0 / layout.id
        image = repo.images(root)[layout.image]
        entities = census_homology.read_entities(proposed, export, image.path.stat().st_size)
    reported = {
        int(row["target"], 16): (row["kind"], row["geometry"])
        for row in census_homology.read_ledger(root / report)
    }
    if entities != reported:
        raise KbError(f"{report}: target operands differ from the checked L0 census", code=3)
    return {**planned_texts, Path(name): text}, planned_model


def _check_layout(
    layout: Layout,
    root: Path,
    *,
    census_plan: l0.Census | None = None,
) -> None:
    failures = (
        l0.check_layout(layout, root)
        if census_plan is None
        else l0.check_layout(layout, root, census_plan=census_plan)
    )
    if failures:
        raise KbError(
            "family L0 gate fails: "
            + "; ".join(f"{item.path}: {item.message}" for item in failures),
            code=3,
        )


def _format_dry_run_diff(root: Path, texts: Mapping[Path, str | None]) -> str:
    differences: list[str] = []
    for relative, after in texts.items():
        target = root / relative
        before = target.read_bytes().decode("utf-8") if target.exists() else ""
        differences.extend(
            difflib.unified_diff(
                before.splitlines(keepends=True),
                (after or "").splitlines(keepends=True),
                "a/" + relative.as_posix(),
                "b/" + relative.as_posix(),
            )
        )
    return "".join(differences)


def apply(  # noqa: PLR0913, PLR0917
    operation: str,
    family_id: str,
    image: str,
    layout: str | None,
    report: Path | str,
    metadata: Mapping[str, object] | None = None,
    *,
    root: Path = repo.ROOT,
    dry_run: bool = False,
    batch: Path | None = None,
    log: Callable[..., object] = print,
) -> str:
    """Prepare registry and report, publish both through synchronization."""
    from tools import rom_homology  # noqa: PLC0415

    request = _ApplyRequest(
        operation=operation,
        family_id=family_id,
        image=image,
        layout=layout,
        report=report,
        metadata=metadata,
        root=root,
        dry_run=dry_run,
        batch=batch,
        log=log,
    )
    try:
        return _apply(request)
    except rom_homology.HomologyError as error:
        raise KbError(str(error), code=3) from error


def _prepare_model_and_texts(
    request: _ApplyRequest,
    text: str,
) -> tuple[Model, dict[Path, str | None]]:
    overlay: dict[Path, str | None] = {repo.HOMOLOGY: text}
    layouts = repo.layouts(request.root, overlay)
    if request.batch is None:
        for changed in layouts.values():
            if changed.family == request.family_id:
                _check_layout(changed, request.root)
    elif request.operation != "new":
        raise KbError("initial bindings require a new family", code=2)
    elif (
        request.layout is None
        or not (request.root / repo.L0 / request.layout / l0.MANIFEST).is_file()
    ):
        raise KbError(f"family L0 gate fails: {request.layout} has no L0 export", code=3)
    model = kb_compile.build(request.root, overlay)
    texts = dict(overlay)
    if request.batch is None:
        failures = write._issues(model)  # noqa: SLF001
        if failures:
            raise KbError(
                "family model adds unresolved gate failures: "
                + "; ".join(
                    f"{item.check}: {item.subject}: {item.message}" for item in failures.values()
                ),
                code=3,
            )
    else:
        assert request.layout is not None  # noqa: S101
        initial, model = _initial_bindings(
            write.read_batch(request.batch),
            layouts[request.layout],
            model,
            request.root,
            request.report,
        )
        texts.update(initial)
    return model, texts


def _apply(request: _ApplyRequest) -> str:
    from tools import rom_homology  # noqa: PLC0415

    root = request.root
    with lock.held(root):
        path = root / repo.HOMOLOGY
        original = path.read_text(encoding="utf-8")
        evidence = census(root / request.report, request.image, root)
        text = prepared(
            original,
            request.operation,
            image=request.image,
            layout=request.layout,
            family_id=request.family_id,
            evidence=evidence,
            metadata=request.metadata,
        )
        _validate(text, root)
        model, texts = _prepare_model_and_texts(request, text)
        projection = Path("rom-images/homology.csv")
        rendered = rom_homology.build_report(root / repo.CATALOG, path, homology_text=text)
        texts[projection] = rendered
        if request.dry_run:
            return _format_dry_run_diff(root, texts)
        tx_texts: dict[Path | str, str | None] = dict(texts)
        with publication.transaction(root, tx_texts):
            store.write(root, texts)
            try:
                # Rebuild from the published registry and images, independently of
                # the proposed text used to prepare the publication.
                checked = rom_homology.build_report(root / repo.CATALOG, path)
                rom_homology.check_report(root / projection, checked)
                kb_compile.cached.cache_clear()
                graph.sync_held(root, False, request.log, model)  # noqa: FBT003
            except rom_homology.HomologyError as error:
                raise KbError(
                    f"{error}; publication journal retained; run `uv run kb recover --status`",
                    code=3,
                ) from error
        return (
            f"family {request.operation} {request.family_id}: "
            f"{request.image}; source and stock gates pass"
        )
