"""Source-only tests of NetworkX hook dispatch and fallback contracts.

The fake core always declines native execution. These tests deliberately exercise
Python wrapper behavior without requiring a compiled Epona extension.
"""
from __future__ import annotations

from collections import Counter
import inspect
import os
from pathlib import Path
import random
import runpy
import sys
from types import ModuleType, SimpleNamespace

import pytest

nx = pytest.importorskip("networkx")


@pytest.fixture
def installed(monkeypatch):
    originals = {
        name: getattr(nx, name)
        for name in ("betweenness_centrality", "triangles",
                     "single_source_dijkstra_path_length")
    }
    if "backend" not in inspect.signature(originals["triangles"]).parameters:
        pytest.skip("NetworkX version has no backend dispatch interface")

    calls = Counter()
    sentinel = object()

    def decline(name):
        def invoke(*args):
            calls[name] += 1
            return sentinel
        return invoke

    loader = ModuleType("epona.native_loader")
    loader.CORE_AVAILABLE = True
    loader.HOOK_AVAILABLE = False
    loader.GUARD_FALLBACK = sentinel
    loader.hook = None
    loader.core = SimpleNamespace(
        make_html_escaper=None,
        try_nx_betweenness_unweighted=decline("betweenness"),
        try_nx_triangles=decline("triangles"),
        try_nx_dijkstra_length=decline("dijkstra"),
    )
    registry_module = ModuleType("epona.tier1.registry")
    registry_module.KernelRegistry = object
    monkeypatch.setitem(sys.modules, "epona.native_loader", loader)
    monkeypatch.setitem(sys.modules, "epona.tier1.registry", registry_module)

    class Registry:
        def __init__(self):
            self._telemetry = SimpleNamespace(
                tier1_hits=Counter(), tier1_fallbacks=Counter(),
                tier1_stat_providers=[],
            )
            self.callbacks = []
            self.uninstallers = []

        def register_module_hook(self, name, callback):
            if name == "networkx" or name.startswith("networkx."):
                self.callbacks.append((name, callback))

        def register_uninstall_hook(self, callback):
            self.uninstallers.append(callback)

        def uninstall(self):
            for callback in reversed(self.uninstallers):
                callback()

    source = Path(os.environ.get(
        "EPONA_APP_HOOKS_SOURCE",
        str(Path(__file__).resolve().parents[1] / "src/epona/tier1/app_hooks.py"),
    ))
    registry = Registry()
    register = runpy.run_path(str(source))["register_app_hooks"]
    register(registry)
    try:
        for name, callback in registry.callbacks:
            callback(sys.modules[name])
        for name, original in originals.items():
            assert getattr(nx, name) is not original, name
        yield originals, calls, registry
    finally:
        registry.uninstall()
        for name, original in originals.items():
            setattr(nx, name, original)


@pytest.mark.parametrize("name,extra", [
    ("betweenness_centrality", ()),
    ("triangles", ()),
    ("single_source_dijkstra_path_length", (0,)),
])
def test_explicit_backend_preserves_dispatch(installed, name, extra):
    originals, calls, _ = installed
    graph = nx.path_graph(8)
    fn = getattr(nx, name)
    original = originals[name]
    assert fn(graph, *extra, backend="networkx") == original(
        graph, *extra, backend="networkx"
    )
    with pytest.raises(Exception) as expected:
        original(graph, *extra, backend="__epona_missing_backend__")
    with pytest.raises(type(expected.value)) as actual:
        fn(graph, *extra, backend="__epona_missing_backend__")
    assert actual.value.args == expected.value.args
    assert not calls


def test_mutable_seed_not_consumed_before_fallback(installed):
    originals, calls, _ = installed
    graph = nx.path_graph(8)
    expected_rng = random.Random(42)
    actual_rng = random.Random(42)
    expected = originals["betweenness_centrality"](graph, k=3, seed=expected_rng)
    actual = nx.betweenness_centrality(graph, k=3, seed=actual_rng)
    assert actual == expected
    assert actual_rng.getstate() == expected_rng.getstate()
    assert not calls


def test_global_rng_not_consumed_before_fallback(installed):
    originals, calls, _ = installed
    graph = nx.path_graph(8)
    prior = random.getstate()
    try:
        random.seed(42)
        expected = originals["betweenness_centrality"](graph, k=3)
        expected_state = random.getstate()
        random.seed(42)
        actual = nx.betweenness_centrality(graph, k=3)
        assert actual == expected
        assert random.getstate() == expected_state
        assert not calls
    finally:
        random.setstate(prior)


def test_integer_seed_still_reaches_native_attempt(installed):
    originals, calls, _ = installed
    graph = nx.path_graph(8)
    expected = originals["betweenness_centrality"](graph, k=3, seed=42)
    assert nx.betweenness_centrality(graph, k=3, seed=42) == expected
    assert calls["betweenness"] == 1


def test_invalid_seed_delegates_even_without_sampling(installed):
    originals, calls, _ = installed
    graph = nx.path_graph(8)
    seed = object()
    with pytest.raises(Exception) as expected:
        originals["betweenness_centrality"](graph, seed=seed)
    with pytest.raises(type(expected.value)) as actual:
        nx.betweenness_centrality(graph, seed=seed)
    assert actual.value.args == expected.value.args
    assert not calls


def test_uninstall_preserves_later_monkeypatch(installed):
    _, _, registry = installed
    def replacement(*args, **kwargs):
        return "third-party replacement"
    nx.triangles = replacement
    registry.uninstall()
    assert nx.triangles is replacement
