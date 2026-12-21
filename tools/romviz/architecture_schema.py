"""Schema constants, dataclasses, helpers, and ledger loader for firmware architecture."""

from __future__ import annotations

import csv
import re
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

if TYPE_CHECKING:
    from collections import Counter
    from collections.abc import Iterable, Mapping

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / "defs" / "registries" / "JK08A.architecture.toml"
SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
REFERENCE_RE = re.compile(r"^(?:(function|map|axis|signal|register):)?([0-9a-f]{8})$")
SPEC_ADDRESS_RE = re.compile(
    r"(?<![0-9A-Za-z_])(?:0x([0-9A-Fa-f]{1,8})"
    r"|(?:thunk_FUN|FUN|DAT|LAB)_([0-9A-Fa-f]{4,8})"
    r"|([0-9A-Fa-f]{8}))(?![0-9A-Za-z_])"
)
LANES = ("flow", "support")
DIRECTIONS = ("input", "output", "bidirectional")
SIGNS = ("positive", "negative", "none")
EFFECTS = (
    "adds",
    "compares",
    "converts",
    "copies",
    "detects",
    "drives",
    "feeds",
    "filters",
    "gates",
    "indexes",
    "integrates",
    "learns",
    "limits",
    "looks-up",
    "masks",
    "multiplies",
    "overrides",
    "receives",
    "scales",
    "schedules",
    "selects",
    "stores",
    "subtracts",
    "transmits",
)
EDGE_KINDS = ("data", "control", "call", "access", "pair")
FLOW_KINDS = frozenset({"data", "control"})
REVIEWED_KINDS = ("function", "map", "axis", "signal", "register")
NODE_KINDS = (*REVIEWED_KINDS, "ram", "io", "rom", "other")
KIND_ORDER = {kind: index for index, kind in enumerate(NODE_KINDS)}
IO_BASE = 0xFFFFC000
RAM_BASE = 0xFFFE0000
ROM_LIMIT = 0x00200000
CONTRACT_PREFIX = "Not arithmetic: "
SOURCE_KEYS = ("functions", "variables", "findings", "maps", "axes", "presentation")
TOP_KEYS = frozenset(
    {"schema_version", "rom", "summary", "sources", "stage", "block", "endpoint", "chain"}
)
STAGE_KEYS = frozenset({"id", "name", "lane", "summary"})
BLOCK_KEYS = frozenset(
    {"id", "name", "stage", "summary", "specs", "functions", "maps", "signals", "generic"}
)
ENDPOINT_KEYS = frozenset(
    {"id", "name", "direction", "block", "peripheral", "summary", "registers", "functions", "specs"}
)
CHAIN_KEYS = frozenset({"id", "name", "summary", "quantity", "output", "specs", "step"})
STEP_KEYS = frozenset({"from", "to", "effect", "sign", "via", "note", "specs", "research"})
# Evidence columns per ledger: (row kind, ranked property, evidence column).
EVIDENCE_COLUMNS = {
    "functions": (("confidence", "evidence"), ("contract_conf", "contract_evidence")),
    "variables": (("confidence", "evidence"),),
    "findings": (("confidence", "evidence"), ("scale_conf", "scale_evidence")),
    "axes": (("scale_conf", "scale_evidence"),),
}
LABEL_KINDS = {
    "Func": ("function",),
    "Reg": ("signal", "register"),
    "Map": ("map",),
    "Axis": ("axis",),
}
# The blocks of this stage hold reviewed components whose functional role the
# ledgers do not establish yet; a map they read has a block but no role.
UNATTRIBUTED_STAGE = "unattributed"


class ChainImpact(TypedDict):
    sign: str | None
    steps: list[int]


class Flow(TypedDict):
    weight: int
    carriers: Counter[str]


class DownstreamResult(TypedDict):
    distance: dict[str, int]
    blocks: Counter[str]
    endpoints: list[str]
    endpointDistance: dict[str, int]


class ArchitectureError(ValueError):
    """Raised when the architecture source disagrees with the tracked ledgers."""

    def __init__(self, errors: Iterable[str]) -> None:
        self.errors: list[str] = list(errors)
        super().__init__("\n".join(self.errors))


def _repo_path(value: str | Path) -> Path:
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


def _display_path(path: str | Path) -> str:
    path = Path(path)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _read_csv(path: str | Path) -> list[dict[str, str]]:
    with Path(path).open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        rows: list[dict[str, str]] = []
        for row in reader:
            row["_line"] = str(reader.line_num)
            rows.append(row)
    return rows


def first_sentence(value: str | None, fallback: str = "", limit: int = 96) -> str:
    """Return the first sentence of a ledger statement, shortened to a label."""
    text = " ".join((value or "").strip().split())
    if not text:
        return fallback
    match = re.search(r"(?<=[.!?])\s", text)
    sentence = text[: match.start()] if match is not None else text
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 3].rstrip() + "..."


def _contract_statement(row: Mapping[str, str]) -> str:
    """Return a function contract without its classification prefix."""
    text = row.get("contract", "").strip()
    if text.startswith(CONTRACT_PREFIX):
        text = text[len(CONTRACT_PREFIX) :]
        text = text[:1].upper() + text[1:]
    return text


def address_kind(value: str) -> str:
    """Classify an address that no ledger row names."""
    number = int(value, 16)
    if number >= IO_BASE:
        return "io"
    if number >= RAM_BASE:
        return "ram"
    if number < ROM_LIMIT:
        return "rom"
    return "other"


def _normalize(address: str) -> str:
    return f"{int(address, 16):08x}"


def spec_addresses(text: str) -> set[str]:
    """Return every address a specification names in a normalized form."""
    found: set[str] = set()
    for match in SPEC_ADDRESS_RE.finditer(text):
        value = next(group for group in match.groups() if group)
        if match.group(3) and not any(character.isdigit() for character in value):
            continue
        found.add(_normalize(value))
    return found


def combine_sign(first: str, second: str) -> str:
    """Compose the signs of two consecutive chain steps."""
    if "none" in (first, second):
        return "none"
    return "positive" if first == second else "negative"


def merge_signs(signs: Iterable[str]) -> str | None:
    """Collapse the composed signs of every path into one impact statement."""
    unique = set(signs)
    if not unique:
        return None
    if len(unique) == 1:
        return next(iter(unique))
    return "mixed"


@dataclass
class Node:
    id: str
    kind: str
    addr: str
    label: str
    text: str = ""
    note: str = ""
    confidence: str = ""
    role: str = ""
    units: str = ""
    source: str = ""
    meta: dict[str, object] = field(default_factory=dict)
    block: str | None = None
    pinned: bool = False

    @property
    def reviewed(self) -> bool:
        return self.kind in REVIEWED_KINDS


@dataclass
class Edge:
    source: str
    target: str
    kind: str
    roles: set[str] = field(default_factory=set)
    origins: set[str] = field(default_factory=set)


@dataclass
class Stage:
    id: str
    name: str
    lane: str
    summary: str


@dataclass
class Block:
    id: str
    name: str
    stage: str
    summary: str
    specs: tuple[str, ...]
    functions: tuple[str, ...]
    maps: tuple[str, ...]
    signals: tuple[str, ...]
    generic: bool


@dataclass
class Endpoint:
    id: str
    name: str
    direction: str
    block: str
    peripheral: str
    summary: str
    registers: tuple[str, ...]
    functions: tuple[str, ...]
    specs: tuple[str, ...]


@dataclass
class Step:
    source: str
    target: str
    effect: str
    sign: str
    via: tuple[str, ...]
    note: str
    specs: tuple[str, ...]
    support: str = ""
    research: dict[str, object] | None = None


@dataclass
class Chain:
    id: str
    name: str
    summary: str
    quantity: str
    output: str
    specs: tuple[str, ...]
    steps: list[Step]
    impact: dict[str, ChainImpact] = field(default_factory=dict)


def chain_domain(identifier: str) -> str:
    """Classify a chain by the subsystem named in its stable identifier."""
    words = set(identifier.split("-"))
    for domain, keywords in (
        ("CVTC / VVEL", {"cvtc", "vvel", "cam"}),
        ("Diagnostics / DTC", {"diagnostic", "diagnostics", "dtc", "monitor"}),
        ("Ignition", {"ignition", "knock", "spark", "dwell"}),
        ("Fuel", {"fuel", "injector", "injection", "lambda", "afr", "mixture"}),
        ("Airflow / MAF", {"airflow", "maf", "load", "apc"}),
        ("Sensors", {"sensor", "speed", "temperature", "pedal", "adc"}),
        ("Actuators", {"actuator", "throttle", "fan", "purge", "relay", "solenoid"}),
    ):
        if words & keywords:
            return domain
    return "Other"


class Ledgers:
    """Tracked ledger rows keyed by normalized address."""

    def __init__(self, sources: Mapping[str, str], rom: str) -> None:
        self.paths: dict[str, Path] = {key: _repo_path(sources[key]) for key in SOURCE_KEYS}
        self.rows: dict[str, dict[str, dict[str, str]]] = {
            key: {row["addr"].strip().lower(): row for row in _read_csv(self.paths[key])}
            for key in ("functions", "variables", "findings", "axes")
        }
        self.map_rows: dict[str, dict[str, str]] = {
            row["table"].strip().lower(): row for row in _read_csv(self.paths["maps"])
        }
        with self.paths["presentation"].open("rb") as source:
            document = tomllib.load(source)
        self.presentation: dict[str, dict[str, str]] = {
            _normalize(key): {
                name: str(value).replace("{target_rom}", rom)
                for name, value in table.items()
                if name in {"name", "category"}
            }
            for key, table in document.get("table", {}).items()
        }

    @property
    def functions(self) -> dict[str, dict[str, str]]:
        return self.rows["functions"]

    @property
    def variables(self) -> dict[str, dict[str, str]]:
        return self.rows["variables"]

    @property
    def findings(self) -> dict[str, dict[str, str]]:
        return self.rows["findings"]

    @property
    def axes(self) -> dict[str, dict[str, str]]:
        return self.rows["axes"]
