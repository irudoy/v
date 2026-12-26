"""Extract diagnostic inventories from a Nissan factory ESM source pack."""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
import tempfile
import tomllib
from pathlib import Path

from tools.diagnostics._extract_esm_items import (
    data_monitor_row_groups,
    first_column_names,
    first_column_rows,
    grouped_table_boundaries,
    paired_monitor_item_key,
    remove_semantic_column_overlap,
    repeated_section_heading,
    split_name_unit,
    standalone_active_test_items,
    standalone_work_support_items,
    unit_value,
    valid_item_name,
)
from tools.diagnostics._extract_esm_layout import (
    bullet_column_positions,
    clean_semantic_value,
    first_following_cell_positions,
    semantic_cell_text,
    semantic_content_column_positions,
    semantic_keywords,
    semantic_only_cell_positions,
    semantic_prefix,
    semantic_table_data_start,
    semantic_table_end,
    semantic_text_continues,
    semantic_text_is_terminal,
    table_layout,
)
from tools.diagnostics._extract_esm_pages import (
    can_signals,
    canonical_ecu_key,
    carry_kind,
    dtc_definitions,
    dtc_first_column_text,
    explicit_kinds,
    fragment_id,
    header_positions,
    infer_ecu_id,
    next_dtc_qualifier,
    page_heading,
    page_label,
    parse_dtc_title,
    previous_dtc_qualifier,
    previous_dtc_title,
    route_character_count,
    section_code,
    table_of_contents_page,
    title_score,
)
from tools.diagnostics._extract_esm_paragraphs import (
    closest_row_group,
    semantic_column_paragraphs,
    status_reference_paragraphs,
)
from tools.diagnostics._extract_esm_schema import (
    CAN_FIELDS,
    DATASET_ID,
    DEFAULT_PACK,
    DISCOVERY_FIELDS,
    DOCUMENT_FIELDS,
    DTC_FIELDS,
    ECU_LABEL_ALIASES,
    ENGINE_TAG_RE,
    EXPECTED_COUNTS,
    HEADER_LINES,
    HEADER_NAMES,
    INFOID_RE,
    KIND_PATTERNS,
    MENTION_PATTERNS,
    MODE_HEADING_RE,
    NAME_CONTINUATIONS,
    OPERATION_FIELDS,
    PAGE_LABEL_RE,
    PAGE_SIDEBAR_CODES,
    PARAMETER_FIELDS,
    QUOTED_OPERATION_RE,
    REFERENCE_POPPLER_VERSION,
    RESERVED_PREFIXES,
    TABLE_COLUMN_PATTERNS,
    TABLE_MARKERS,
    UNIT_ATOMS,
    UNPARSED_FIELDS,
    VEHICLE_ID,
    SourcePack,
    join_table_text,
    load_pack,
    page_sidebar_start,
    page_vehicle_id,
    row_int,
    strip_page_sidebar,
    validate_inventory,
)
from tools.diagnostics._extract_esm_sections import (
    diagnostic_operations,
    diagnostic_parameters,
    dtc_work_support_rows,
    leading_structured_section,
    leading_table_kind,
    service_setting_rows,
    structured_section,
    structured_sections,
)
from tools.diagnostics._extract_esm_semantic import semantic_table_rows
from tools.diagnostics.catalog import (
    REFS,
    ROOT,
    CatalogError,
    extract_dtc_codes,
    require_unique,
    sha256_file,
    sha256_text,
    slug,
    write_csv,
    write_jsonl,
)

__all__ = [
    "CAN_FIELDS",
    "DATASET_ID",
    "DEFAULT_PACK",
    "DISCOVERY_FIELDS",
    "DOCUMENT_FIELDS",
    "DTC_FIELDS",
    "ECU_LABEL_ALIASES",
    "ENGINE_TAG_RE",
    "EXPECTED_COUNTS",
    "HEADER_LINES",
    "HEADER_NAMES",
    "INFOID_RE",
    "KIND_PATTERNS",
    "MENTION_PATTERNS",
    "MODE_HEADING_RE",
    "NAME_CONTINUATIONS",
    "OPERATION_FIELDS",
    "PAGE_LABEL_RE",
    "PAGE_SIDEBAR_CODES",
    "PARAMETER_FIELDS",
    "QUOTED_OPERATION_RE",
    "REFERENCE_POPPLER_VERSION",
    "REFS",
    "RESERVED_PREFIXES",
    "ROOT",
    "TABLE_COLUMN_PATTERNS",
    "TABLE_MARKERS",
    "UNIT_ATOMS",
    "UNPARSED_FIELDS",
    "VEHICLE_ID",
    "CatalogError",
    "SourcePack",
    "build",
    "bullet_column_positions",
    "can_signals",
    "canonical_ecu_key",
    "carry_kind",
    "check",
    "clean_semantic_value",
    "closest_row_group",
    "data_monitor_row_groups",
    "diagnostic_operations",
    "diagnostic_parameters",
    "dtc_definitions",
    "dtc_first_column_text",
    "dtc_work_support_rows",
    "explicit_kinds",
    "first_column_names",
    "first_column_rows",
    "first_following_cell_positions",
    "fragment_id",
    "grouped_table_boundaries",
    "header_positions",
    "infer_ecu_id",
    "join_table_text",
    "leading_structured_section",
    "leading_table_kind",
    "load_pack",
    "main",
    "next_dtc_qualifier",
    "page_heading",
    "page_label",
    "page_sidebar_start",
    "page_vehicle_id",
    "paired_monitor_item_key",
    "parse_dtc_title",
    "parser",
    "pdf_page_count",
    "pdf_pages",
    "poppler_versions",
    "previous_dtc_qualifier",
    "previous_dtc_title",
    "remove_semantic_column_overlap",
    "repeated_section_heading",
    "route_character_count",
    "run_text",
    "section_code",
    "semantic_cell_text",
    "semantic_column_paragraphs",
    "semantic_content_column_positions",
    "semantic_keywords",
    "semantic_only_cell_positions",
    "semantic_prefix",
    "semantic_table_data_start",
    "semantic_table_end",
    "semantic_table_rows",
    "semantic_text_continues",
    "semantic_text_is_terminal",
    "service_setting_rows",
    "split_name_unit",
    "standalone_active_test_items",
    "standalone_work_support_items",
    "status_reference_paragraphs",
    "strip_page_sidebar",
    "structured_section",
    "structured_sections",
    "subprocess",
    "table_layout",
    "table_of_contents_page",
    "title_score",
    "unit_value",
    "valid_item_name",
    "validate_inventory",
    "write",
]


def run_text(command: list[str]) -> str:
    try:
        completed = subprocess.run(  # noqa: S603
            command,
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except FileNotFoundError as error:
        raise CatalogError(f"required command not found: {command[0]}") from error
    except subprocess.CalledProcessError as error:
        message = error.stderr.strip() or f"exit status {error.returncode}"
        raise CatalogError(f"{' '.join(command)}: {message}") from error
    return completed.stdout


def poppler_versions() -> dict[str, str]:
    """Identify the installed PDF producers without substituting a runner."""
    versions: dict[str, str] = {}
    for tool in ("pdftotext", "pdfinfo"):
        try:
            result = subprocess.run(  # noqa: S603
                [tool, "-v"],
                check=True,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
        except FileNotFoundError as error:
            raise CatalogError(f"required command not found: {tool}; install Poppler") from error
        except subprocess.CalledProcessError as error:
            raise CatalogError(f"{tool} -v: {error.stderr.strip() or error.returncode}") from error
        match = re.search(rf"(?m)^{tool} version (\S+)", result.stdout + result.stderr)
        if match is None:
            raise CatalogError(f"{tool} -v does not report its version")
        versions[tool] = str(match.group(1))
    return versions


def pdf_page_count(path: Path) -> int:
    output = run_text(["pdfinfo", str(path)])
    match = re.search(r"(?m)^Pages:\s+(\d+)\s*$", output)
    if not match:
        raise CatalogError(f"{path}: pdfinfo did not report a page count")
    return int(match.group(1))


def pdf_pages(path: Path) -> list[str]:
    output = run_text(["pdftotext", "-layout", str(path), "-"])
    pages = output.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    return [page.rstrip() + "\n" for page in pages]


_EXPECTED_ROW_KINDS = frozenset(
    {"dtc_index", "data_monitor", "active_test", "work_support", "can_signal_matrix"}
)


def _extract_page_fragments(  # noqa: PLR0913, PLR0917
    page_info: tuple[int, str, str, str, str],
    kinds: list[str],
    page_start_kind: str,
    pack: SourcePack,
    catalog: dict[str, list[dict[str, object]]],
    tracker: tuple[set[tuple[int, str]], list[dict[str, object]]],
) -> int:
    pdf_page, text, label, document_id, stem = page_info
    parsed_page_kinds, doc_unparsed = tracker
    vehicle_id = page_vehicle_id(text, pack, f"{stem} page {pdf_page}")
    info_match = INFOID_RE.search(text)
    info_id = info_match.group(1) if info_match else ""
    for kind in kinds:
        fid = fragment_id(document_id, pdf_page, kind)
        fragment: dict[str, object] = {
            "id": fid,
            "dataset_id": pack.dataset_id,
            "document_id": document_id,
            "pdf_page": pdf_page,
            "page_label": label,
            "info_id": info_id,
            "kind": kind,
            "heading": page_heading(text),
            "ecu_id": infer_ecu_id(stem, text, vehicle_id),
            "vehicle_id": vehicle_id,
            **({"page_start_kind": page_start_kind} if page_start_kind else {}),
            "dtc_codes": extract_dtc_codes(text),
            "text_sha256": sha256_text(text),
            "text": text,
        }
        catalog["fragments"].append(fragment)
        parsed_dtcs = dtc_definitions(fragment)
        parsed_parameters = diagnostic_parameters(fragment)
        parsed_operations = diagnostic_operations(fragment)
        parsed_signals = can_signals(fragment)
        catalog["dtc_definitions"].extend(parsed_dtcs)
        catalog["diagnostic_parameters"].extend(parsed_parameters)
        catalog["diagnostic_operations"].extend(parsed_operations)
        catalog["can_signals"].extend(parsed_signals)
        parsed_count = (
            len(parsed_dtcs) + len(parsed_parameters) + len(parsed_operations) + len(parsed_signals)
        )
        if parsed_count > 0:
            parsed_page_kinds.add((pdf_page, kind))
        elif kind in _EXPECTED_ROW_KINDS:
            doc_unparsed.append(
                {
                    "id": f"{fid}:unparsed",
                    "dataset_id": pack.dataset_id,
                    "document_id": document_id,
                    "pdf_page": pdf_page,
                    "page_label": label,
                    "kind": kind,
                    "reason": "recognized section produced no structured rows",
                    "source_fragment_id": fid,
                }
            )
    return len(kinds)


def _extract_document(
    path: Path,
    pack: SourcePack,
    catalog: dict[str, list[dict[str, object]]],
) -> None:
    pages = pdf_pages(path)
    expected_pages = pdf_page_count(path)
    if len(pages) != expected_pages:
        raise CatalogError(
            f"{path}: pdftotext returned {len(pages)} pages, pdfinfo reports {expected_pages}"
        )
    labels = [page_label(page) for page in pages]
    document_id = f"{pack.dataset_id}:{slug(path.stem)}"
    catalog["documents"].append(
        {
            "id": document_id,
            "dataset_id": pack.dataset_id,
            "filename": path.name,
            "title": path.stem,
            "section_code": section_code(labels, path.stem),
            "sha256": sha256_file(path),
            "page_count": expected_pages,
            "source_path": path.name,
        }
    )

    all_text = "\n".join(pages)
    fragment_count = 0
    previous_kind = ""
    previous_page = 0
    parsed_page_kinds: set[tuple[int, str]] = set()
    doc_unparsed: list[dict[str, object]] = []
    for pdf_page, text in enumerate(pages, 1):
        explicit = explicit_kinds(text)
        page_start_kind = (
            leading_table_kind(text, previous_kind)
            if set(explicit) & {"data_monitor", "active_test", "work_support"}
            else ""
        )
        inherited = carry_kind(previous_kind, text, pdf_page - previous_page)
        kinds = list(explicit)
        if inherited and inherited not in kinds:
            kinds.insert(0, inherited)
        if page_start_kind and page_start_kind not in kinds:
            kinds.insert(0, page_start_kind)
        if explicit:
            previous_kind = kinds[-1]
            previous_page = pdf_page
        elif not kinds:
            previous_kind = ""
            previous_page = 0
        fragment_count += _extract_page_fragments(
            (pdf_page, text, labels[pdf_page - 1], document_id, path.stem),
            kinds,
            page_start_kind,
            pack,
            catalog,
            (parsed_page_kinds, doc_unparsed),
        )
    # Suppress page-bottom orphan headings whose table starts and parses on page N+1.
    catalog["unparsed"].extend(
        row
        for row in doc_unparsed
        if (row_int(row, "pdf_page") + 1, str(row["kind"])) not in parsed_page_kinds
    )
    catalog["discovery"].append(
        {
            "document_id": document_id,
            **{kind: bool(pattern.search(all_text)) for kind, pattern in MENTION_PATTERNS.items()},
            "fragments": fragment_count,
            "dtc_tokens": len(set(extract_dtc_codes(all_text))),
        }
    )


def build(
    source_root: Path,
    pack: SourcePack,
) -> dict[str, list[dict[str, object]]]:
    pdfs = sorted(source_root.glob("*.pdf"), key=lambda path: path.name.casefold())
    if len(pdfs) != pack.expected_documents:
        raise CatalogError(
            f"{source_root}: found {len(pdfs)} PDF files, expected {pack.expected_documents}"
        )

    catalog: dict[str, list[dict[str, object]]] = {
        "documents": [],
        "discovery": [],
        "fragments": [],
        "dtc_definitions": [],
        "diagnostic_parameters": [],
        "diagnostic_operations": [],
        "can_signals": [],
        "unparsed": [],
    }
    for number, path in enumerate(pdfs, 1):
        print(f"[{number:02d}/{len(pdfs)}] {path.name}", flush=True)
        _extract_document(path, pack, catalog)

    for key in (
        "documents",
        "fragments",
        "dtc_definitions",
        "diagnostic_parameters",
        "diagnostic_operations",
        "can_signals",
        "unparsed",
    ):
        require_unique(catalog[key], ("id",))
    validate_inventory(pack, catalog)
    return catalog


def write(output: Path, catalog: dict[str, list[dict[str, object]]]) -> None:
    write_csv(output / "documents.csv", DOCUMENT_FIELDS, catalog["documents"])
    write_csv(output / "discovery.csv", DISCOVERY_FIELDS, catalog["discovery"])
    write_jsonl(output / "fragments.jsonl", catalog["fragments"])
    write_csv(output / "dtc_definitions.csv", DTC_FIELDS, catalog["dtc_definitions"])
    write_csv(
        output / "diagnostic_parameters.csv",
        PARAMETER_FIELDS,
        catalog["diagnostic_parameters"],
    )
    write_csv(
        output / "diagnostic_operations.csv",
        OPERATION_FIELDS,
        catalog["diagnostic_operations"],
    )
    write_csv(output / "can_signals.csv", CAN_FIELDS, catalog["can_signals"])
    write_csv(output / "unparsed.csv", UNPARSED_FIELDS, catalog["unparsed"])


def check(output: Path, catalog: dict[str, list[dict[str, object]]]) -> None:
    """Byte-compare every declared ESM output using the same renderer as write."""
    with tempfile.TemporaryDirectory(prefix="vq-esm-check-") as directory:
        rendered = Path(directory)
        write(rendered, catalog)
        names = {path.name for path in rendered.iterdir()}
        actual = {path.name for path in output.glob("*.csv")}
        if (output / "fragments.jsonl").exists():
            actual.add("fragments.jsonl")
        failures = [f"{output / name}: unexpected projection" for name in sorted(actual - names)]
        for name in sorted(names):
            path = output / name
            if not path.is_file():
                failures.append(f"{path}: missing projection")
            elif path.read_bytes() != (rendered / name).read_bytes():
                failures.append(f"{path}: differs from extraction")
        if failures:
            raise CatalogError("ESM projection drift: " + "; ".join(failures))


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(description=__doc__)
    result.add_argument("source_root", type=Path)
    result.add_argument(
        "--pack",
        type=Path,
        default=DEFAULT_PACK,
        help="source pack TOML that names the dataset and its output directory",
    )
    result.add_argument(
        "--output",
        type=Path,
        default=None,
        help="output directory; defaults to the source pack directory",
    )
    result.add_argument(
        "--check",
        action="store_true",
        help="extract, validate inventory and compare output bytes without writing",
    )
    return result


def main() -> int:
    args = parser().parse_args()
    source_root = args.source_root.expanduser().resolve()
    try:
        pack = load_pack(args.pack.expanduser().resolve())
        versions = poppler_versions()
        print(
            "Poppler: "
            + ", ".join(f"{tool}={version}" for tool, version in versions.items())
            + f"; reference={REFERENCE_POPPLER_VERSION}"
        )
        catalog = build(source_root, pack)
        output = args.output if args.output is not None else pack.output
        if args.check:
            check(output, catalog)
        else:
            write(output, catalog)
    except (OSError, CatalogError, tomllib.TOMLDecodeError) as error:
        print(error, file=sys.stderr)
        return 1
    print(
        "ESM: "
        f"documents={len(catalog['documents'])}, "
        f"fragments={len(catalog['fragments'])}, "
        f"dtc_definitions={len(catalog['dtc_definitions'])}, "
        f"parameters={len(catalog['diagnostic_parameters'])}, "
        f"operations={len(catalog['diagnostic_operations'])}, "
        f"can_signals={len(catalog['can_signals'])}, "
        f"unparsed={len(catalog['unparsed'])}"
    )
    if not args.check:
        try:
            shown = output.relative_to(ROOT)
        except ValueError:
            shown = output
        print(f"Wrote {shown}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
