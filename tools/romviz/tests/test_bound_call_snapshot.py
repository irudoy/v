"""The architecture snapshot retains every source call its symbols can render."""

import pytest

from kb import api as kb_api


@pytest.mark.slow
@pytest.mark.graph
def test_current_snapshot_retains_every_renderable_source_call(knowledge):
    keys = knowledge.symbol_keys
    fingerprint, original = kb_api.raw_bound_calls(kb_api.ROOT)
    assert fingerprint == knowledge.fingerprint
    expected = [
        row
        for row in original
        if f"{row['layout']}-{row['source']:08x}/fn" in keys
        and f"{row['layout']}-{row['target']:08x}/fn" in keys
    ]
    assert expected and knowledge.calls == expected
    assert all(meaning in knowledge.meanings for meaning in knowledge.symbols)
    assert all(
        target["to"] in knowledge.meanings
        for analogs in knowledge.analogs.values()
        for target in analogs
    )
