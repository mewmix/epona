"""Tests for guarded NetworkX link prediction C iterators (Phase 2c)."""

from __future__ import annotations

import gc
import weakref

import pytest

import epona

nx = pytest.importorskip("networkx")


def _fresh_install():
    epona.uninstall()
    epona.install(enable_zig_jit=False, enable_library_pipelines=True, enable_networkx_link_prediction=True)


def test_jaccard_and_preferential_attachment_parity():
    g = nx.les_miserables_graph()
    nodes = list(g.nodes())
    pairs = [(nodes[i], nodes[j]) for i in range(0, len(nodes), 2) for j in range(i + 1, len(nodes), 3)]

    epona.uninstall()
    exp_jac = list(nx.jaccard_coefficient(g, pairs))
    exp_pa = list(nx.preferential_attachment(g, pairs))

    _fresh_install()
    try:
        it_jac = nx.jaccard_coefficient(g, pairs)
        assert iter(it_jac) is it_jac
        got_jac = list(it_jac)
        assert got_jac == exp_jac

        it_pa = nx.preferential_attachment(g, tuple(pairs))
        assert iter(it_pa) is it_pa
        got_pa = list(it_pa)
        assert got_pa == exp_pa

        stats = epona.stats()
        assert stats["tier1"]["by_kernel_hits"].get("networkx.jaccard_coefficient", 0) >= 1
        assert stats["tier1"]["by_kernel_hits"].get("networkx.preferential_attachment", 0) >= 1
    finally:
        epona.uninstall()


def test_isolated_nodes_self_loops_and_type_parity():
    g = nx.Graph()
    g.add_nodes_from(["a", "b", "c", "d", 1000, 2000])
    g.add_edge("a", "b")
    g.add_edge("a", "a")  # self-loop on a
    g.add_edge("b", "b")  # self-loop on b
    g.add_edge("a", "c")
    g.add_edge("b", "c")
    # d, 1000, 2000 are isolated

    pairs = [
        ("a", "b"),
        ("a", "a"),
        ("a", "c"),
        ("d", 1000),
        (1000, 2000),
        ("d", "d"),
    ]

    epona.uninstall()
    exp_jac = list(nx.jaccard_coefficient(g, pairs))
    exp_pa = list(nx.preferential_attachment(g, pairs))

    _fresh_install()
    try:
        got_jac = list(nx.jaccard_coefficient(g, pairs))
        got_pa = list(nx.preferential_attachment(g, pairs))
        assert got_jac == exp_jac
        assert got_pa == exp_pa
        # Exact int 0 (not 0.0) when union_size == 0
        for (_, _, s_got), (_, _, s_exp) in zip(got_jac, exp_jac):
            assert type(s_got) is type(s_exp)
        for (_, _, s_got), (_, _, s_exp) in zip(got_pa, exp_pa):
            assert type(s_got) is type(s_exp)
    finally:
        epona.uninstall()


def test_edge_cases_exceptions_live_mutation_and_fallback():
    g = nx.path_graph(5)
    dg = nx.DiGraph([(0, 1), (1, 2)])
    mg = nx.MultiGraph([(0, 1), (0, 1)])

    _fresh_install()
    try:
        # DiGraph / MultiGraph raise NetworkXNotImplemented
        with pytest.raises(nx.NetworkXNotImplemented):
            list(nx.jaccard_coefficient(dg, [(0, 2)]))
        with pytest.raises(nx.NetworkXNotImplemented):
            list(nx.preferential_attachment(mg, [(0, 1)]))

        # Eager NodeNotFound before iteration starts
        with pytest.raises(nx.NodeNotFound):
            nx.jaccard_coefficient(g, [(0, 1), (0, 999)])

        # ebunch=None falls back cleanly and matches stock
        epona.uninstall()
        exp_none = sorted(nx.jaccard_coefficient(g))
        _fresh_install()
        got_none = sorted(nx.jaccard_coefficient(g))
        assert got_none == exp_none

        # Generator ebunch falls back cleanly (matching NetworkX's generator exhaustion)
        gen_pairs = ((0, 2) for _ in range(2))
        assert list(nx.jaccard_coefficient(g, gen_pairs)) == []

        # Live graph mutation observed between next() calls
        it = nx.jaccard_coefficient(g, [(0, 2), (0, 4)])
        first = next(it)
        assert first == (0, 2, 0.5)
        g.add_edge(0, 3)  # Now 0 and 4 share neighbor 3!
        second = next(it)
        assert second == (0, 4, 0.5)

        # GC cycle safety
        class _Sentinel:
            pass

        marker = _Sentinel()
        cyc_pairs: list = [(0, 1)]
        it2 = nx.jaccard_coefficient(g, cyc_pairs)
        cyc_pairs.append((it2, marker))
        ref = weakref.ref(marker)
        del it2, cyc_pairs, marker
        gc.collect()
        assert ref() is None
    finally:
        epona.uninstall()


def test_custom_hash_not_probed_before_fallback():
    calls = []

    class Node:
        def __hash__(self):
            calls.append("hash")
            return 23

    node = Node()
    graph = nx.Graph()
    graph.add_edge(node, 2)
    graph.add_edge(2, 3)
    pairs = [(node, 3)]
    calls.clear()
    expected = list(nx.jaccard_coefficient(graph, pairs))
    stock_calls = calls[:]
    _fresh_install()
    try:
        calls.clear()
        assert list(nx.jaccard_coefficient(graph, pairs)) == expected
        assert calls == stock_calls
        assert not epona.stats()["tier1"]["by_kernel_hits"].get("networkx.jaccard_coefficient")
    finally:
        epona.uninstall()
