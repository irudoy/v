"""Normalize the pinned 370Z-CAN-Logger source tree into diagnostic catalogs."""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from tools.diagnostics._import_370z_schema import (  # noqa: E402
    CAN_BINDING_FIELDS,
    CAN_FRAME_FIELDS,
    CAN_SIGNAL_FIELDS,
    DATASET_ID,
    DEFAULT_OUTPUT,
    DEFAULT_SOURCE_ROOT,
    DOCUMENT_FIELDS,
    ECU_ID,
    PARAMETER_FIELDS,
    REQUEST_FIELDS,
    REVISION,
    SOURCE_FILES,
    SOURCE_LICENSE,
    SOURCE_URL,
    VEHICLE_ID,
    build_documents,
    build_parameters_and_requests,
    clean_can_id,
    document_id,
    parameter_row,
    parse_float,
    parse_period_ms,
    read_csv_rows,
    request_row,
    source_fragment,
)
from tools.diagnostics.catalog import (  # noqa: E402
    REFS,
    ROOT,
    CatalogError,
    keyed_slug,
    require_pinned_git_tree,
    require_pinned_snapshot,
    require_unique,
    write_csv,
    write_jsonl,
)
from tools.diagnostics.check_projection import check as check_projection  # noqa: E402

__all__ = [
    "CAN_BINDING_FIELDS",
    "CAN_FRAME_FIELDS",
    "CAN_SIGNAL_FIELDS",
    "DATASET_ID",
    "DEFAULT_OUTPUT",
    "DEFAULT_SOURCE_ROOT",
    "DOCUMENT_FIELDS",
    "ECU_ID",
    "PARAMETER_FIELDS",
    "REFS",
    "REQUEST_FIELDS",
    "REVISION",
    "ROOT",
    "SOURCE_FILES",
    "SOURCE_LICENSE",
    "SOURCE_URL",
    "VEHICLE_ID",
    "CatalogError",
    "binding",
    "build",
    "build_can_bindings",
    "build_can_frames",
    "build_can_signals",
    "build_documents",
    "build_parameters_and_requests",
    "check_projection",
    "clean_can_id",
    "decoder_fragments",
    "document_id",
    "main",
    "parameter_row",
    "parse_float",
    "parse_period_ms",
    "parser",
    "read_csv_rows",
    "request_row",
    "source_fragment",
    "write",
]


def build_can_frames(
    source_root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    frames: list[dict[str, object]] = []
    fragments: list[dict[str, object]] = []

    id_rows, source_fragments = read_csv_rows(source_root, "candata/ids.csv")
    fragments.extend(source_fragments)
    for row in id_rows:
        raw_id = row.get("CAN IDs", "")
        if not re.fullmatch(r"[0-9A-Fa-f]{1,8}", raw_id):
            continue
        can_id = clean_can_id(raw_id)
        fragment_id = row["_fragment_id"]
        frames.append(
            {
                "id": f"{fragment_id}:frame:{can_id.lower()}",
                "dataset_id": DATASET_ID,
                "vehicle_id": VEHICLE_ID,
                "bus": "z34-primary-can",
                "can_id": can_id,
                "dlc": parse_float(row.get("Unnamed: 1", "")),
                "period_ms": "",
                "source": "",
                "function": "",
                "interpretation": row.get("NOTES", ""),
                "verification_status": "community_observed",
                "applicability_status": "homologous_community",
                "source_fragment_id": fragment_id,
            }
        )

    description_rows, source_fragments = read_csv_rows(
        source_root, "candata/370z_can.csv", delimiter=";"
    )
    fragments.extend(source_fragments)
    for row in description_rows:
        can_id = clean_can_id(row["CAN ID (Hexadecimal)"])
        fragment_id = row["_fragment_id"]
        frames.append(
            {
                "id": f"{fragment_id}:frame:{can_id.lower()}",
                "dataset_id": DATASET_ID,
                "vehicle_id": VEHICLE_ID,
                "bus": "z34-primary-can",
                "can_id": can_id,
                "dlc": "",
                "period_ms": parse_period_ms(row.get("Frequency/Interval", "")),
                "source": row.get("Source/Function (Inferred)", ""),
                "function": row.get("Source/Function (Inferred)", ""),
                "interpretation": row.get("Data Bytes (Interpretation of Key Bytes)", ""),
                "verification_status": "community_inferred",
                "applicability_status": "homologous_community",
                "source_fragment_id": fragment_id,
            }
        )
    return frames, fragments


def build_can_signals(
    source_root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    signals: list[dict[str, object]] = []
    fragments: list[dict[str, object]] = []
    for relative_path in ("candata/signals.csv", "candata/more_signals.csv"):
        rows, source_fragments = read_csv_rows(source_root, relative_path)
        fragments.extend(source_fragments)
        for row in rows:
            name = row.get("Signal name/Connecting unit", "")
            if not name:
                continue
            transmitters = []
            receivers = []
            for column, value in row.items():
                if column.startswith(("_", "Unnamed:")):
                    continue
                normalized = value.upper().strip()
                ecu = column.rstrip("*0123456789").strip()
                if normalized == "T":
                    transmitters.append(ecu)
                elif normalized == "R":
                    receivers.append(ecu)
            if not transmitters and not receivers:
                continue
            fragment_id = row["_fragment_id"]
            signals.append(
                {
                    "id": f"{fragment_id}:signal:{keyed_slug(name)}",
                    "dataset_id": DATASET_ID,
                    "name": name,
                    "vehicle_id": VEHICLE_ID,
                    "bus": "z34-primary-can",
                    "transmitters": sorted(transmitters),
                    "receivers": sorted(receivers),
                    "can_id": "",
                    "dlc": "",
                    "period_ms": "",
                    "start_bit": "",
                    "bit_length": "",
                    "byte_order": "",
                    "signed": "",
                    "factor": "",
                    "addend": "",
                    "unit": "",
                    "binding_status": "unknown",
                    "source_fragment_id": fragment_id,
                }
            )
    return signals, fragments


def decoder_fragments(
    source_root: Path,
) -> tuple[dict[str, dict[str, object]], list[dict[str, object]]]:
    relative_path = "can_decoder_cli.py"
    lines = (source_root / relative_path).read_text(encoding="utf-8").splitlines()
    starts = []
    for number, line in enumerate(lines, 1):
        match = re.search(r"\b(?:if|elif) can_id == (0x[0-9A-Fa-f]+)", line)
        if match:
            starts.append((number, clean_can_id(match.group(1))))
    result: dict[str, dict[str, object]] = {}
    fragments: list[dict[str, object]] = []
    for index, (start, can_id) in enumerate(starts):
        end = starts[index + 1][0] - 1 if index + 1 < len(starts) else start
        if index + 1 == len(starts):
            for number in range(start + 1, len(lines) + 1):
                if re.match(r"\s*return decoded\s*$", lines[number - 1]):
                    end = number - 1
                    break
        text = "\n".join(lines[start - 1 : end]) + "\n"
        fragment = source_fragment(relative_path, start, end, "can_decoder", text, heading=can_id)
        result[can_id] = fragment
        fragments.append(fragment)
    return result, fragments


def binding(  # noqa: PLR0913
    fragments: dict[str, dict[str, object]],
    can_id: str,
    signal_name: str,
    *,
    byte_offset: int,
    byte_length: int,
    byte_order: str,
    signed: bool,
    factor: object,
    addend: object,
    unit: str,
    formula: str,
    value_map: str = "",
    approximate: bool = False,
) -> dict[str, object]:
    fragment_id = str(fragments[can_id]["id"])
    return {
        "id": f"{fragment_id}:binding:{keyed_slug(signal_name)}",
        "dataset_id": DATASET_ID,
        "vehicle_id": VEHICLE_ID,
        "bus": "z34-primary-can",
        "can_id": can_id,
        "signal_name": signal_name,
        "byte_offset": byte_offset,
        "byte_length": byte_length,
        "bit_offset": 0,
        "bit_length": byte_length * 8,
        "byte_order": byte_order,
        "signed": signed,
        "factor": factor,
        "addend": addend,
        "unit": unit,
        "formula": formula,
        "value_map": value_map,
        "verification_status": ("community_approximate" if approximate else "community_defined"),
        "applicability_status": "homologous_community",
        "source_fragment_id": fragment_id,
    }


def build_can_bindings(
    source_root: Path,
) -> tuple[list[dict[str, object]], list[dict[str, object]]]:
    fragments, source_fragments = decoder_fragments(source_root)
    rows = [
        binding(
            fragments,
            "0x180",
            "Engine speed",
            byte_offset=0,
            byte_length=2,
            byte_order="big",
            signed=False,
            factor=0.125,
            addend=0,
            unit="rpm",
            formula="((A << 8) + B) / 8",
        ),
        binding(
            fragments,
            "0x180",
            "Throttle pedal position",
            byte_offset=5,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=100 / 255,
            addend=0,
            unit="%",
            formula="F / 255 * 100",
        ),
        binding(
            fragments,
            "0x1F9",
            "Engine speed",
            byte_offset=2,
            byte_length=2,
            byte_order="big",
            signed=False,
            factor=0.125,
            addend=0,
            unit="rpm",
            formula="((C << 8) + D) / 8",
        ),
        binding(
            fragments,
            "0x280",
            "Vehicle speed",
            byte_offset=4,
            byte_length=2,
            byte_order="big",
            signed=False,
            factor=0.01,
            addend=0,
            unit="km/h",
            formula="((E << 8) + F) / 100",
            approximate=True,
        ),
        binding(
            fragments,
            "0x002",
            "Steering angle",
            byte_offset=0,
            byte_length=2,
            byte_order="little",
            signed=True,
            factor=0.1,
            addend=0,
            unit="degree",
            formula="signed16((B << 8) + A) / 10",
        ),
        binding(
            fragments,
            "0x551",
            "Engine coolant temperature",
            byte_offset=0,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=1,
            addend=-40,
            unit="degC",
            formula="A - 40",
            approximate=True,
        ),
        binding(
            fragments,
            "0x551",
            "Cruise control set point",
            byte_offset=4,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=1,
            addend=0,
            unit="km/h",
            formula="E; zero means unavailable",
        ),
        binding(
            fragments,
            "0x551",
            "Cruise control status",
            byte_offset=5,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=1,
            addend=0,
            unit="",
            formula="F == 2",
            value_map="2=Active;other=Inactive",
        ),
        binding(
            fragments,
            "0x216",
            "Clutch position",
            byte_offset=0,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=1,
            addend=0,
            unit="",
            formula="A",
            value_map="100=Engaged;108=Pressed",
        ),
        binding(
            fragments,
            "0x421",
            "Gear position",
            byte_offset=0,
            byte_length=1,
            byte_order="big",
            signed=False,
            factor=1,
            addend=0,
            unit="",
            formula="A",
            value_map="16=Reverse;24=Neutral;128=First",
        ),
    ]
    return rows, source_fragments


def build(source_root: Path) -> dict[str, list[dict[str, object]]]:
    if source_root.resolve() == DEFAULT_SOURCE_ROOT.resolve():
        require_pinned_snapshot(
            source_root, REVISION, SOURCE_URL, SOURCE_FILES, expected_license=SOURCE_LICENSE
        )
    else:
        require_pinned_git_tree(source_root, REVISION, SOURCE_FILES)
    documents = build_documents(source_root)
    parameters, requests, parameter_fragments = build_parameters_and_requests(source_root)
    frames, frame_fragments = build_can_frames(source_root)
    signals, signal_fragments = build_can_signals(source_root)
    bindings, decoder_source_fragments = build_can_bindings(source_root)
    fragments = parameter_fragments + frame_fragments + signal_fragments + decoder_source_fragments

    for rows, key in (
        (documents, ("id",)),
        (fragments, ("id",)),
        (parameters, ("id",)),
        (requests, ("id",)),
        (frames, ("id",)),
        (signals, ("id",)),
        (bindings, ("id",)),
    ):
        require_unique(rows, key)
    fragment_ids = {str(row["id"]) for row in fragments}
    for collection in (parameters, requests, frames, signals, bindings):
        for row in collection:
            if row["source_fragment_id"] not in fragment_ids:
                raise CatalogError(f"{row['id']}: missing fragment {row['source_fragment_id']}")
    return {
        "documents": documents,
        "fragments": fragments,
        "diagnostic_parameters": parameters,
        "diagnostic_requests": requests,
        "can_frames": frames,
        "can_signals": signals,
        "can_bindings": bindings,
    }


def write(output: Path, catalog: dict[str, list[dict[str, object]]]) -> None:
    write_csv(output / "documents.csv", DOCUMENT_FIELDS, catalog["documents"])
    write_jsonl(output / "fragments.jsonl", catalog["fragments"])
    write_csv(
        output / "diagnostic_parameters.csv",
        PARAMETER_FIELDS,
        catalog["diagnostic_parameters"],
    )
    write_csv(
        output / "diagnostic_requests.csv",
        REQUEST_FIELDS,
        catalog["diagnostic_requests"],
    )
    write_csv(output / "can_frames.csv", CAN_FRAME_FIELDS, catalog["can_frames"])
    write_csv(output / "can_signals.csv", CAN_SIGNAL_FIELDS, catalog["can_signals"])
    write_csv(output / "can_bindings.csv", CAN_BINDING_FIELDS, catalog["can_bindings"])


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("source_root", type=Path, nargs="?", default=DEFAULT_SOURCE_ROOT)
    result.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    result.add_argument(
        "--check", action="store_true", help="validate and byte-compare outputs without writing"
    )
    return result


def main() -> int:
    args = parser().parse_args()
    source_root = args.source_root.expanduser().resolve()
    try:
        catalog = build(source_root)
        if args.check:
            check_projection(args.output, catalog, write)
    except (OSError, KeyError, CatalogError) as error:
        print(error, file=sys.stderr)
        return 1
    print(
        "370Z-CAN-Logger: "
        f"documents={len(catalog['documents'])}, "
        f"fragments={len(catalog['fragments'])}, "
        f"parameters={len(catalog['diagnostic_parameters'])}, "
        f"requests={len(catalog['diagnostic_requests'])}, "
        f"can_frames={len(catalog['can_frames'])}, "
        f"can_signals={len(catalog['can_signals'])}, "
        f"can_bindings={len(catalog['can_bindings'])}"
    )
    if not args.check:
        write(args.output, catalog)
        try:
            shown = args.output.relative_to(ROOT)
        except ValueError:
            shown = args.output
        print(f"Wrote {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
