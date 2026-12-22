"""Check executable constants and registry bindings against machine owners."""

from __future__ import annotations

import argparse
import ast
import csv
import io
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from kb.repo import KbError

from kb import spec as kb_spec

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from patches import runtime_targets  # noqa: E402
from tools import rom_supersessions  # noqa: E402
from tools.mapkit import dtc_projection  # noqa: E402

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping, Sequence

COMPOSE = "tools/memgraph/docker-compose.yml"
EXPORT_OWNER = "tools/rom_sources.py"
TELEMETRY_PROFILE = "patches/can_telemetry/can-telemetry-profile.toml"
IMAGE_REGISTRY = "rom-images/roms.csv"
IDENTITY_REGISTRY = "defs/rom-identities.toml"
HOMOLOGY_REGISTRY = "rom-images/homology.toml"
CHECKSUM_REGISTRY = "patches/checksum-layouts.toml"
SUPERSESSION_REGISTRY = "defs/rom-supersessions.toml"
ATLAS_MANIFESTS = "tools/romviz/roms/"
KB_BENCH = "tools/kb/bench.toml"

# Primary references are transcriptions of external documents.
UNSCANNED = ("refs/",)
# The tests of this gate carry drifted copies on purpose.
DRIFT_FIXTURES = ("tools/tests/test_single_source.py",)
TEXT_SUFFIXES = (".py", ".sh", ".toml", ".yml", ".java", ".js")
LOOPBACK_HOSTS = ("localhost", "127.0.0.1")
EXPORT_PATH = re.compile(r"(?:~|\$\{?HOME\}?)((?:/[\w.-]+)*?/ghidra-projects)(?![\w.-])")
CAN_ID_DEFAULTS = (
    re.compile(
        r"\b(?:DEFAULT_CAN_ID|can_id|candidate_id)(?:\s*:\s*int)?\s*=\s*"
        r"(0x[0-9A-Fa-f]+)"
    ),
    re.compile(r'"--(?:can|candidate)-id",[^\n]*?\bdefault=(0x[0-9A-Fa-f]+)'),
)
CAN_ID_COMMAND = re.compile(r"--(?:can|candidate)-id[ =](0x[0-9A-Fa-f]+)")


class SourceError(Exception):
    """An executable copy or registry binding differs from its machine owner."""


def _text(path: str | Path) -> str:
    return (ROOT / path).read_text(encoding="utf-8")


def _toml(path: str | Path) -> dict[str, Any]:
    return tomllib.loads(_text(path))


def _single(path: str | Path, pattern: str) -> str:
    """Read the one capture an owning file is required to carry."""
    found = [str(match.group(1)) for match in re.finditer(pattern, _text(path), re.MULTILINE)]
    if len(found) != 1:
        raise SourceError(
            f"{path} carries {len(found)} values matching {pattern!r}, exactly one is required"
        )
    return found[0]


def _tracked(*suffixes: str) -> Iterator[str]:
    """Scan tracked and new non-ignored files before they enter a commit."""
    git_bin = shutil.which("git") or "git"
    listed = subprocess.run(  # noqa: S603
        [git_bin, "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    ).stdout.decode("utf-8")
    for path in sorted(set(filter(None, listed.split("\0")))):
        if path.startswith(UNSCANNED) or path in DRIFT_FIXTURES or not (ROOT / path).is_file():
            continue
        if not suffixes or path.endswith(suffixes):
            yield path


def _is_test(path: str) -> bool:
    return "/tests/" in path or Path(path).name.startswith("test_")


def bolt_uri() -> str:
    port = _single(COMPOSE, r'^\s*- "127\.0\.0\.1:(\d+):7687"')
    return f"bolt://localhost:{port}"


def check_graph_endpoint() -> int:
    """Require every Bolt URI to reach the port the compose file publishes."""
    expected = bolt_uri()
    port = expected.rsplit(":", 1)[1]
    constants = 0
    for path in _tracked(*TEXT_SUFFIXES):
        text = _text(path)
        if path.endswith(".py"):
            for value in re.findall(r'^BOLT = "([^"]*)"$', text, re.MULTILINE):
                constants += 1
                if value != expected:
                    raise SourceError(f"{path} connects to {value}, {COMPOSE} publishes {expected}")
        for host, found in re.findall(r"bolt://([\w.-]+):(\d+)", text):
            if host not in LOOPBACK_HOSTS or found != port:
                raise SourceError(
                    f"{path} names bolt://{host}:{found}, {COMPOSE} publishes {expected}"
                )
    if not constants:
        raise SourceError("no tracked module declares a BOLT endpoint")
    return constants


def export_root() -> str:
    return _single(EXPORT_OWNER, r'^EXPORT_ROOT = Path\("([^"]+)"\)\.expanduser\(\)$')


def check_export_root() -> str:
    """Require every Ghidra export path to sit under the one export root."""
    expected = export_root()
    for path in _tracked(*TEXT_SUFFIXES):
        for found in EXPORT_PATH.findall(_text(path)):
            if "~" + found != expected:
                raise SourceError(f"{path} names ~{found}, {EXPORT_OWNER} exports under {expected}")
    return expected


def telemetry_can_id() -> int:
    return int(_single(TELEMETRY_PROFILE, r"^candidate_can_id = (0x[0-9A-Fa-f]+)$"), 16)


def check_can_id() -> int:
    """Require executable defaults and commands to use the profile CAN ID."""
    expected = telemetry_can_id()
    copies = 0
    for path in _tracked(".py", ".sh"):
        if _is_test(path):
            continue
        text = _text(path)
        patterns = (*CAN_ID_DEFAULTS, CAN_ID_COMMAND)
        if not path.endswith(".py"):
            patterns = (CAN_ID_COMMAND,)
        for pattern in patterns:
            for value in pattern.findall(text):
                copies += 1
                if int(value, 16) != expected:
                    raise SourceError(
                        f"{path} defaults the telemetry CAN ID to {value}, "
                        f"{TELEMETRY_PROFILE} declares {expected:#X}"
                    )
    return copies


def _is_can_dashboard_name(name: str) -> bool:
    return name in ("tools.can_dashboard", "can_dashboard") or name.startswith(
        ("tools.can_dashboard.", "can_dashboard.")
    )


def _resolve_import_from(path: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    parts = list(Path(path).with_suffix("").parts)
    # In Python, both pkg/mod.py and pkg/__init__.py belong to package pkg:
    # level=1 drops the filename (mod or __init__), level=2 climbs one parent, etc.
    base = [] if node.level > len(parts) else parts[: -node.level]
    if node.module is not None and node.module:
        base.extend(node.module.split("."))
    return ".".join(base)


def _imports_can_dashboard(path: str, source: str) -> str | None:
    tree = ast.parse(source, filename=path)
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            module = _resolve_import_from(path, node)
            if _is_can_dashboard_name(module):
                return f"from {module} import ..."
            for alias in node.names:
                qualified = f"{module}.{alias.name}" if module else alias.name
                if _is_can_dashboard_name(qualified):
                    return f"from {module or '.'} import {alias.name}"
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if _is_can_dashboard_name(alias.name):
                    return f"import {alias.name}"
    return None


def check_dashboard_import_boundary() -> int:
    """Enforce zero imports of the retired tools.can_dashboard package in the repository."""
    checked = 0
    for path in _tracked(".py"):
        checked += 1
        found = _imports_can_dashboard(path, _text(path))
        if found is not None:
            raise SourceError(
                f"{path} imports tools.can_dashboard ({found}); "
                "use tools.logs or tools.mapkit instead"
            )
    return checked


def check_kb_questions() -> int:
    """Validate benchmark contracts directly in their machine owner."""
    questions = _toml(KB_BENCH)["question"]
    identifiers: set[int] = set()
    for question in questions:
        try:
            kb_spec.expectations(question)
            kb_spec.needs(question)
        except KbError as error:
            raise SourceError(f"{KB_BENCH}: {error}") from error
        number = question.get("id")
        if not isinstance(number, int) or number in identifiers:
            raise SourceError(f"{KB_BENCH}: duplicate or invalid question id {number!r}")
        identifiers.add(number)
        if not isinstance(question.get("budget"), int) or question["budget"] <= 0:
            raise SourceError(f"{KB_BENCH}: question {number} requires a positive budget")
        if not isinstance(question.get("command"), str) or not question["command"].startswith(
            "kb "
        ):
            raise SourceError(f"{KB_BENCH}: question {number} requires a KB command")
    return len(questions)


def _image_rows() -> list[dict[str, str]]:
    return [
        {str(key): str(val) for key, val in row.items() if key is not None}
        for row in csv.DictReader(io.StringIO(_text(IMAGE_REGISTRY)))
    ]


def _row_stage(row: Mapping[str, str | None]) -> str:
    rom = row.get("rom")
    if rom is None or not rom:
        return ""
    return (row.get("stage") or "").strip() or "active"


def registered_labels(*, include_parked: bool = False) -> tuple[str, ...]:
    all_labels = [row["rom"] for row in _image_rows() if row["rom"]]
    if len(all_labels) != len(set(all_labels)):
        raise SourceError(f"{IMAGE_REGISTRY} repeats a ROM label")
    if include_parked:
        return tuple(all_labels)
    return tuple(row["rom"] for row in _image_rows() if row["rom"] and _row_stage(row) != "parked")


def _layout_labels() -> frozenset[str]:
    labels = [
        rom for layout in _toml(CHECKSUM_REGISTRY)["layout"].values() for rom in layout["roms"]
    ]
    if len(labels) != len(set(labels)):
        raise SourceError(f"{CHECKSUM_REGISTRY} assigns a ROM to two layouts")
    return frozenset(labels)


def _homology_members() -> dict[str, frozenset[str]]:
    return {
        name: frozenset(family["members"])
        for name, family in _toml(HOMOLOGY_REGISTRY)["family"].items()
    }


RUNTIME_FAMILIES = (
    (runtime_targets.EXACT_FAMILY, runtime_targets.EXACT_ROMS),
    (runtime_targets.RELOCATED_8MFK_FAMILY, runtime_targets.RELOCATED_8MFK_ROMS),
    (runtime_targets.SH7059_1ND_FAMILY, runtime_targets.SH7059_1ND_ROMS),
    (runtime_targets.SH7059_1ME3B_FAMILY, runtime_targets.SH7059_1ME3B_ROMS),
    (runtime_targets.SH7059_1EK7A_FAMILY, runtime_targets.SH7059_1EK7A_ROMS),
    (runtime_targets.SH7058_JK78C_FAMILY, runtime_targets.SH7058_JK78C_ROMS),
)


def _check_runtime_families(members: Mapping[str, frozenset[str]]) -> None:
    for family, roms in RUNTIME_FAMILIES:
        if not set(roms) <= members.get(family, frozenset()):
            raise SourceError(
                f"patches/runtime_targets.py places {sorted(roms)} in {family}, "
                f"{HOMOLOGY_REGISTRY} declares {sorted(members.get(family, ()))}"
            )


def _check_supersessions(
    labels: frozenset[str],
    identities: frozenset[str],
    layouts: frozenset[str],
    exact_code_roms: frozenset[str],
) -> None:
    try:
        supersessions = rom_supersessions.parse_registry(
            _toml(SUPERSESSION_REGISTRY),
            source_name=SUPERSESSION_REGISTRY,
        )
    except rom_supersessions.SupersessionError as error:
        raise SourceError(str(error)) from error
    overlap = frozenset(supersessions) & exact_code_roms
    if overlap:
        raise SourceError(
            f"{SUPERSESSION_REGISTRY} sources {sorted(overlap)} collide with {HOMOLOGY_REGISTRY}"
        )
    for source, entry in supersessions.items():
        if entry.target not in labels:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"is not an active image in {IMAGE_REGISTRY}"
            )
        if entry.target not in identities:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"is missing from {IDENTITY_REGISTRY}"
            )
        if entry.target not in layouts:
            raise SourceError(
                f"{SUPERSESSION_REGISTRY} target {entry.target} for {source} "
                f"has no layout in {CHECKSUM_REGISTRY}"
            )


def _check_dtc_projections(labels: frozenset[str], canonical_inheritors: frozenset[str]) -> None:
    registries = frozenset(
        Path(path).name.removesuffix(".dtc.csv")
        for path in _tracked(".dtc.csv")
        if path.startswith("defs/")
    )
    projected = {dtc_projection.SOURCE_ROM, *dtc_projection.projected_roms()}
    expected_dtc = labels - canonical_inheritors
    if projected != expected_dtc:
        raise SourceError(
            f"tools/mapkit/dtc_projection.py projects {sorted(projected)}, "
            f"{IMAGE_REGISTRY} minus {HOMOLOGY_REGISTRY} canonical inheritors requires "
            f"{sorted(expected_dtc)}"
        )
    if registries != projected:
        raise SourceError(
            f"defs holds DTC registries for {sorted(registries)}, "
            f"tools/mapkit/dtc_projection.py projects {sorted(projected)}"
        )


def check_rom_registries() -> int:
    """Hold every ROM label set to the image registry and to its family."""
    labels = frozenset(registered_labels())
    manifests = frozenset(
        Path(path).stem for path in _tracked(".toml") if path.startswith(ATLAS_MANIFESTS)
    )
    if manifests != labels:
        raise SourceError(
            f"atlas manifests {sorted(manifests)} differ from the images "
            f"{sorted(labels)} of {IMAGE_REGISTRY}"
        )
    identities = frozenset(_toml(IDENTITY_REGISTRY)["rom"])
    layouts = _layout_labels()
    for registry, found in (
        (IDENTITY_REGISTRY, identities),
        (CHECKSUM_REGISTRY, layouts),
    ):
        if not found <= labels:
            raise SourceError(f"{registry} names unregistered images {sorted(found - labels)}")
    if not identities <= layouts:
        raise SourceError(
            f"definition targets {sorted(identities - layouts)} have no "
            f"layout in {CHECKSUM_REGISTRY}"
        )
    _check_runtime_families(_homology_members())
    homology_families = _toml(HOMOLOGY_REGISTRY)["family"]
    canonical_inheritors = frozenset(
        member
        for family in homology_families.values()
        if family.get("kind") == "exact-code"
        and family.get("same_address_inheritance")
        and family.get("canonical") == dtc_projection.SOURCE_ROM
        for member in family.get("members", ())
        if member != dtc_projection.SOURCE_ROM
    )
    exact_code_roms = frozenset(
        member
        for family in homology_families.values()
        if family.get("kind") == "exact-code" and family.get("same_address_inheritance")
        for member in family.get("members", ())
    )
    if canonical_inheritors != set(dtc_projection.INHERITED_ROMS):
        raise SourceError(
            f"tools/mapkit/dtc_projection.py shares the canonical registry with "
            f"{sorted(dtc_projection.INHERITED_ROMS)}, {HOMOLOGY_REGISTRY} "
            f"declares {sorted(canonical_inheritors)}"
        )
    _check_supersessions(labels, identities, layouts, exact_code_roms)
    _check_dtc_projections(labels, canonical_inheritors)
    return len(labels)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate executable constants and machine registry bindings",
    )
    parser.parse_args(argv)
    try:
        check_graph_endpoint()
        check_export_root()
        check_can_id()
        check_dashboard_import_boundary()
        check_kb_questions()
        check_rom_registries()
    except (
        SourceError,
        dtc_projection.DtcProjectionError,
        OSError,
        ValueError,
        KeyError,
    ) as error:
        print(f"single source: {error}", file=sys.stderr)
        return 1
    print("single source: machine constants and ROM registries match")
    return 0


if __name__ == "__main__":
    sys.exit(main())
