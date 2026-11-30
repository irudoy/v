"""Session fixtures for ROM atlas and architecture tests."""

import pytest

from tools.romviz import architecture
from tools.romviz import model


@pytest.fixture(scope="session")
def tracked():
    return architecture.load()


@pytest.fixture(scope="session")
def architecture_cache():
    """Share one graph snapshot and architecture cache across read-only romviz tests."""
    return {}


@pytest.fixture(scope="session")
def atlas(architecture_cache):
    return model.build_atlas(["all"], architecture_cache=architecture_cache)


@pytest.fixture(scope="session")
def rom_models(atlas):
    return {rom["id"]: rom for rom in atlas["roms"]}
