"""Test-local stock inputs with catalog validation before and after use."""

from contextlib import contextmanager
from functools import lru_cache
from pathlib import Path

import pytest

from kb import compile, derive, fingerprint, match, repo
from tools.kb.tests.source_parse_cache import SourceParseCache


@pytest.fixture(scope="session", autouse=True)
def reuse_session_kb_model():
    """Verify the repository KB fingerprint once per worker instead of per test."""
    root = repo.ROOT.resolve()
    digest = fingerprint.compute(root).value
    original_cached = compile.cached
    original_inner = compile._cached
    original_compute = fingerprint.compute

    def cached(target=repo.ROOT):
        if (
            compile._cached is original_inner
            and fingerprint.compute is original_compute
            and Path(target).resolve() == root
        ):
            return compile._cached(root, digest)
        return original_cached(target)

    cached.cache_clear = lambda: compile._cached.cache_clear()
    cached.cache_info = lambda: compile._cached.cache_info()
    compile.cached = cached
    try:
        yield
    finally:
        compile.cached = original_cached
        assert fingerprint.compute(root).value == digest, (
            "KB compiler inputs changed during the test session"
        )


@pytest.fixture(scope="session")
def jk08a_stock_bytes():
    layout = repo.layout("7mfk")
    data = derive.image_bytes(layout)
    yield data
    assert derive.image_bytes(layout) == data, "JK08A stock image changes during the test session"


@pytest.fixture(scope="session")
def _session_source_parse_cache():
    return SourceParseCache()


@pytest.fixture(scope="module")
def reuse_kb_source_parses(request, _session_source_parse_cache):
    cache = _session_source_parse_cache
    cold_start = cache.stats()
    with pytest.MonkeyPatch.context() as patch:
        cache.install(patch)
        yield cache
    results = getattr(request.config, '_kb_source_parse_cache_stats', [])
    results.append(dict(module=request.node.nodeid, cold_start=cold_start, final=cache.stats()))
    request.config._kb_source_parse_cache_stats = results


@contextmanager
def _isolated_function_cache(monkeypatch, module, name, public=None):
    """Keep synthetic cache entries and resets inside their fixture owner."""
    original = getattr(module, name)
    local = lru_cache(**original.cache_parameters())(original.__wrapped__)
    with monkeypatch.context() as patch:
        patch.setattr(module, name, local)
        if public is not None:
            patch.setattr(public, 'cache_clear', local.cache_clear)
            patch.setattr(public, 'cache_info', local.cache_info)
        try:
            yield
        finally:
            local.cache_clear()


@pytest.fixture
def isolated_compiler_cache(monkeypatch):
    with _isolated_function_cache(monkeypatch, compile, '_cached', compile.cached):
        yield


@pytest.fixture
def isolated_literal_pair_cache(monkeypatch):
    with _isolated_function_cache(monkeypatch, derive, '_literal_pairs', derive.literal_pairs):
        yield


@pytest.fixture
def isolated_match_cache(monkeypatch):
    with _isolated_function_cache(monkeypatch, match, '_code'):
        yield
