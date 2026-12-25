"""Shared rendering for native KB graph-backed static diagnostic bindings."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol

from kb import api as kb_api

if TYPE_CHECKING:
    from collections.abc import Iterable, Mapping


class _QuerySession(Protocol):
    def run(
        self,
        query: str,
        parameters: Mapping[str, Any] | None = None,
        **kwargs: object,
    ) -> Iterable[Mapping[str, Any]]: ...


FIELDS = kb_api.MAP_BINDING_FIELDS
MAP_BINDING_QUERIES = kb_api.MAP_BINDING_QUERIES

RELATION_TEXT = {
    "direct": "",
    "map_evidence": "via map evidence",
    "axis": "via map axis",
    "axis_evidence": "via axis evidence",
}
RELATION_RANK = {relation: rank for rank, relation in enumerate(RELATION_TEXT)}


def map_bindings(
    session: _QuerySession,
    rom: str,
    *,
    census_rom: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Return direct and provenance-reachable bindings for each map."""
    return kb_api.map_diagnostic_bindings(session, rom, census_rom=census_rom)


def binding_label(binding: dict[str, Any]) -> str:
    key = str(binding.get("diagnostic_key") or "")
    if binding.get("diagnostic_label") == "DtcCode":
        return f"DTC {key}"
    return str(binding.get("diagnostic_name") or key)


def summarize(
    bindings: Iterable[dict[str, Any]],
) -> tuple[int, list[str]]:
    """Return maximum worklist priority and stable, de-duplicated summaries."""
    normalized = []
    for binding in bindings:
        if not binding or not binding.get("diagnostic_key"):
            continue
        priority = int(binding.get("priority") or 0)
        label = binding_label(binding)
        confidence = str(binding.get("confidence") or "")
        applicability = str(binding.get("applicability") or "")
        relation = str(binding.get("relation") or "direct")
        relation_text = RELATION_TEXT.get(relation, relation)
        relation_roles = sorted({str(role) for role in binding.get("relation_roles", []) if role})
        if relation_text and relation_roles:
            relation_text += ": " + "/".join(relation_roles)
        suffix = ", ".join(value for value in (confidence, applicability, relation_text) if value)
        text = f"{label} [{suffix}]" if suffix else label
        identity = (
            str(binding.get("diagnostic_label") or ""),
            str(binding.get("diagnostic_key") or ""),
            confidence,
            applicability,
        )
        normalized.append(
            (
                priority,
                RELATION_RANK.get(relation, len(RELATION_RANK)),
                label.lower(),
                text,
                identity,
            )
        )

    unique = {}
    for item in normalized:
        previous = unique.get(item[4])
        if (
            previous is None
            or item[1] < previous[1]
            or (item[1] == previous[1] and item[0] > previous[0])
        ):
            unique[item[4]] = item
    ordered = sorted(
        unique.values(),
        key=lambda item: (-item[0], item[2], item[3]),
    )
    return (
        max((item[0] for item in ordered), default=0),
        [item[3] for item in ordered],
    )
