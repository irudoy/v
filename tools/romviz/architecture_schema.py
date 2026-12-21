"""Schema constants, dataclasses, helpers, and ledger loader for firmware architecture."""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
import re
import tomllib


ROOT = Path(__file__).resolve().parents[2]
DEFAULT_SOURCE = ROOT / "defs" / "registries" / "JK08A.architecture.toml"
SCHEMA_VERSION = 1
ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:-[a-z0-9]+)*$")
ADDRESS_RE = re.compile(r"^[0-9a-f]{8}$")
REFERENCE_RE = re.compile(
    r"^(?:(function|map|axis|signal|register):)?([0-9a-f]{8})$"
)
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
NODE_KINDS = REVIEWED_KINDS + ("ram", "io", "rom", "other")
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


class ArchitectureError(ValueError):
    """Raised when the architecture source disagrees with the tracked ledgers."""

    def __init__(self, errors):
        self.errors = list(errors)
        super().__init__("\n".join(self.errors))


def _repo_path(value):
    path = Path(value).expanduser()
    return path if path.is_absolute() else ROOT / path


def _display_path(path):
    path = Path(path)
    try:
        return path.resolve().relative_to(ROOT).as_posix()
    except ValueError:
        return str(path)


def _read_csv(path):
    with Path(path).open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        rows = []
        for row in reader:
            row["_line"] = reader.line_num
            rows.append(row)
    return rows


def first_sentence(value, fallback="", limit=96):
    """Return the first sentence of a ledger statement, shortened to a label."""
    text = " ".join((value or "").strip().split())
    if not text:
        return fallback
    sentence = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
    if len(sentence) <= limit:
        return sentence
    return sentence[: limit - 3].rstrip() + "..."


def _contract_statement(row):
    """Return a function contract without its classification prefix."""
    text = row.get("contract", "").strip()
    if text.startswith(CONTRACT_PREFIX):
        text = text[len(CONTRACT_PREFIX):]
        text = text[:1].upper() + text[1:]
    return text


def address_kind(value):
    """Classify an address that no ledger row names."""
    number = int(value, 16)
    if number >= IO_BASE:
        return "io"
    if number >= RAM_BASE:
        return "ram"
    if number < ROM_LIMIT:
        return "rom"
    return "other"


def _normalize(address):
    return f"{int(address, 16):08x}"


def spec_addresses(text):
    """Return every address a specification names in a normalized form."""
    found = set()
    for match in SPEC_ADDRESS_RE.finditer(text):
        value = next(group for group in match.groups() if group)
        if match.group(3) and not any(character.isdigit() for character in value):
            continue
        found.add(_normalize(value))
    return found


def combine_sign(first, second):
    """Compose the signs of two consecutive chain steps."""
    if "none" in (first, second):
        return "none"
    return "positive" if first == second else "negative"


def merge_signs(signs):
    """Collapse the composed signs of every path into one impact statement."""
    signs = set(signs)
    if not signs:
        return None
    if len(signs) == 1:
        return next(iter(signs))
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
    meta: dict = field(default_factory=dict)
    block: str | None = None
    pinned: bool = False

    @property
    def reviewed(self):
        return self.kind in REVIEWED_KINDS


@dataclass
class Edge:
    source: str
    target: str
    kind: str
    roles: set = field(default_factory=set)
    origins: set = field(default_factory=set)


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
    specs: tuple
    functions: tuple
    maps: tuple
    signals: tuple
    generic: bool


@dataclass
class Endpoint:
    id: str
    name: str
    direction: str
    block: str
    peripheral: str
    summary: str
    registers: tuple
    functions: tuple
    specs: tuple


@dataclass
class Step:
    source: str
    target: str
    effect: str
    sign: str
    via: tuple
    note: str
    specs: tuple
    support: str = ""
    research: dict | None = None


@dataclass
class Chain:
    id: str
    name: str
    summary: str
    quantity: str
    output: str
    specs: tuple
    steps: list
    impact: dict = field(default_factory=dict)


def chain_domain(identifier):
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

    def __init__(self, sources, rom):
        self.paths = {key: _repo_path(sources[key]) for key in SOURCE_KEYS}
        self.rows = {
            key: {
                row["addr"].strip().lower(): row
                for row in _read_csv(self.paths[key])
            }
            for key in ("functions", "variables", "findings", "axes")
        }
        self.map_rows = {
            row["table"].strip().lower(): row
            for row in _read_csv(self.paths["maps"])
        }
        with self.paths["presentation"].open("rb") as source:
            document = tomllib.load(source)
        self.presentation = {
            _normalize(key): {
                name: str(value).replace("{target_rom}", rom)
                for name, value in table.items()
                if name in {"name", "category"}
            }
            for key, table in document.get("table", {}).items()
        }

    @property
    def functions(self):
        return self.rows["functions"]

    @property
    def variables(self):
        return self.rows["variables"]

    @property
    def findings(self):
        return self.rows["findings"]

    @property
    def axes(self):
        return self.rows["axes"]
