"""Shared pytest hooks for ROM atlas and architecture tests."""

import pytest


def pytest_collection_modifyitems(items):
    group = pytest.mark.xdist_group("graph")
    for item in items:
        if item.get_closest_marker("graph") is not None:
            item.add_marker(group)
