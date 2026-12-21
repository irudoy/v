from typing import Any, cast
from unittest.mock import Mock

import pytest
from kb.repo import KbError

from kb import suggest


def test_a_unique_dominant_block_guides_unplaced_members_without_changing_them():
    rows = [
        {"community": 4, "address": address, "block": block}
        for address, block in (
            (0x10, None),
            (0x20, "fuel/block"),
            (0x30, "fuel/block"),
            (0x40, "air/block"),
        )
    ]
    [found] = suggest.communities(rows)
    assert found["blocks"] == ["fuel/block"]
    assert found["votes"] == {"air/block": 1, "fuel/block": 2}
    assert found["placed"] == 3
    assert found["functions"] == [rows[0]]
    assert rows[0]["block"] is None


def test_a_tie_retains_both_alternatives_and_an_unplaced_community_proposes_a_new_block():
    rows = [
        {"community": group, "address": address, "block": block}
        for group, address, block in (
            (1, 0x50, None),
            (1, 0x60, "b/block"),
            (1, 0x70, "a/block"),
            (2, 0x20, None),
            (3, 0x10, "placed/block"),
        )
    ]
    first, second = suggest.communities(rows)
    assert first["new_block"] and first["blocks"] == []
    assert second["blocks"] == ["a/block", "b/block"] and not second["new_block"]


@pytest.mark.parametrize("available", [[], [{"name": suggest.PROCEDURE, "is_write": True}]])
def test_missing_or_writing_mage_procedures_are_refused_without_another_algorithm(available):
    graph = Mock()
    graph.run.return_value = available
    with pytest.raises(KbError) as error:
        suggest.blocks(graph, "7mfk")
    assert error.value.code == 6
    assert graph.run.call_count == 1


def test_suggestions_are_read_only_and_layout_scoped():
    assert "Function {layout: $layout}" in suggest.QUERY
    assert "Location {layout: $layout, space: 'ram'}" in suggest.QUERY
    assert "-[c:CALL]->" in suggest.QUERY
    assert "-[a:ACCESS]->" in suggest.QUERY
    assert "SHARED_RAM" not in suggest.QUERY
    assert "WHERE node:Kb:Function" in suggest.QUERY
    assert "leiden_community_detection.get_subgraph" in suggest.QUERY
    assert "$resolution" in suggest.QUERY
    assert "SET " not in suggest.QUERY and "CREATE " not in suggest.QUERY

    graph = Mock()
    graph.run.side_effect = [
        [{"name": suggest.PROCEDURE, "is_write": False}],
        [{"address": 0x1000, "community": 0, "name": None, "meaning": None, "block": None}],
        [{"kind": "CALL", "count": 3}, {"kind": "ACCESS", "count": 7}],
    ]
    answer = suggest.blocks(graph, "7mfk")
    assert (
        cast("dict[str, Any]", answer.data)["params"]["resolution_parameter"] == suggest.RESOLUTION
    )
    assert answer.data["edges"] == {"CALL": 3, "ACCESS": 7}
    assert "7 RAM accesses" in answer.text()
    assert graph.run.call_args_list[1].kwargs == {
        "layout": "7mfk",
        "rw": suggest.RW_MODES,
        "resolution": suggest.RESOLUTION,
    }
