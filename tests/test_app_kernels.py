"""Differential correctness, isolation, and edge-case tests for Checkpoint 6B app kernels
(SIMD HTML escape for MarkupSafe/Jinja2/Django and CSR graph kernels for NetworkX).
"""

from __future__ import annotations

import builtins
import importlib.util
import math
import random
import subprocess
import sys

import pytest

import epona
from epona.native_loader import GUARD_FALLBACK, core, hook

HAS_MARKUPSAFE = importlib.util.find_spec("markupsafe") is not None
HAS_JINJA2 = importlib.util.find_spec("jinja2") is not None
HAS_DJANGO = importlib.util.find_spec("django") is not None
HAS_NETWORKX = importlib.util.find_spec("networkx") is not None


class _FakeMarkup(str):
    __slots__ = ()

    def __html__(self):
        return self


def test_zero_import_isolation_for_app_hooks():
    """Installing Epona in a clean process must not import markupsafe, jinja2, django, or networkx."""
    code = (
        "import sys, epona\n"
        "with epona.install(enable_zig_jit=False):\n"
        "    pass\n"
        "bad = [m for m in ('markupsafe', 'jinja2', 'django', 'networkx') if m in sys.modules]\n"
        "assert not bad, f'unexpected imports: {bad}'\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert res.returncode == 0, res.stderr


def test_html_escaper_core_modes_unicode_and_boundaries():
    fallback_calls = []

    def fb(x):
        fallback_calls.append(x)
        return _FakeMarkup(f"FB:{x}")

    ms_esc = core.make_html_escaper(_FakeMarkup, 0, True, fb)
    dj_esc = core.make_html_escaper(_FakeMarkup, 1, False, fb)

    samples = [
        "",
        "plain",
        "a" * 15,
        "a" * 16,
        "a" * 17,
        "a" * 31,
        "a" * 32,
        "a" * 33,
        "a&b<c>d\"e'f",
        "x" * 15 + "<" + "y" * 16 + "&" + "z" * 17,
        "café naïve 日本語 🚀 <tag attr=\"val\" & 'q'>",
        ("long_chunk_<script>&\"'" * 200),  # > 2048 bytes -> heap path
    ]
    for s in samples:
        exp_ms = (
            s.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&#34;")
            .replace("'", "&#39;")
        )
        exp_dj = (
            s.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
            .replace("'", "&#x27;")
        )
        r_ms = ms_esc(s)
        assert type(r_ms) is _FakeMarkup
        assert str(r_ms) == exp_ms

        r_dj = dj_esc(s)
        assert type(r_dj) is _FakeMarkup
        assert str(r_dj) == exp_dj

    # passthrough_self=True returns exact _FakeMarkup untouched; False falls back
    already = _FakeMarkup("<b>ok</b>")
    assert ms_esc(already) is already
    assert len(fallback_calls) == 0
    assert dj_esc(already) == _FakeMarkup("FB:<b>ok</b>")
    assert len(fallback_calls) == 1

    # Non-str falls back
    assert ms_esc(12345) == _FakeMarkup("FB:12345")
    hits, fbs = ms_esc.stats()
    assert hits == len(samples) + 1
    assert fbs == 1


def test_html_escape_capsule_direct_attach():
    def my_escape(s):
        return f"PY:{s}"

    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False):
        cap = core.make_html_escape_capsule(_FakeMarkup, 0, True)
        hook.attach_native_capsule(
            my_escape.__code__,
            cap,
            my_escape.__globals__,
            builtins.__dict__,
            watched_types=(_FakeMarkup,) if sys.version_info >= (3, 12) else None,
        )
        r = my_escape("a<b&c'd\"e")
        assert type(r) is _FakeMarkup
        assert str(r) == "a&lt;b&amp;c&#39;d&#34;e"
        # Non-str deopts cleanly to Python body
        assert my_escape(99) == "PY:99"
        assert my_escape("\ud800<&\udfff") == "PY:\ud800<&\udfff"
        assert hook.code_stats(my_escape.__code__)["hits"] >= 1


def test_csr_graph_kernels_core_and_guard_fallbacks():
    # K4 with a self-loop on node "a" and an isolated node "iso"
    adj = {
        "a": {"a": {}, "b": {"w": 2}, "c": {"w": 5}, "d": {"w": 1}},
        "b": {"a": {"w": 2}, "c": {"w": 1}, "d": {"w": 4}},
        "c": {"a": {"w": 5}, "b": {"w": 1}, "d": {"w": 1}},
        "d": {"a": {"w": 1}, "b": {"w": 4}, "c": {"w": 1}},
        "iso": {},
    }
    tri = core.try_nx_triangles(adj, None)
    assert tri == {"a": 3, "b": 3, "c": 3, "d": 3, "iso": 0}
    assert core.try_nx_triangles(adj, "a") == 3
    assert core.try_nx_triangles(adj, ["a", "iso"]) == {"a": 3, "iso": 0}

    # Weighted Dijkstra with exact integer weights -> exact int values
    dist = core.try_nx_dijkstra_length(adj, "a", None, "w")
    assert dist == {"a": 0, "d": 1, "b": 2, "c": 2}
    assert all(type(v) is int for v in dist.values())

    # Cutoff filters out paths > cutoff
    dist_cut = core.try_nx_dijkstra_length(adj, "a", 1, "w")
    assert dist_cut == {"a": 0, "d": 1}

    # Unweighted betweenness (k=1 sampled, endpoints=False -> NaN for source node)
    bc_k1 = core.try_nx_betweenness_unweighted(adj, ["a"], False, True, False)
    assert math.isnan(bc_k1["a"])
    assert not math.isnan(bc_k1["b"])

    # Guard fallbacks: non-dict adj, negative weight, missing source
    assert core.try_nx_triangles([], None) is GUARD_FALLBACK
    bad_w = {"a": {"b": {"w": -1}}, "b": {"a": {"w": -1}}}
    assert core.try_nx_dijkstra_length(bad_w, "a", None, "w") is GUARD_FALLBACK
    assert core.try_nx_dijkstra_length(adj, "missing", None, "w") is GUARD_FALLBACK


@pytest.mark.skipif(not (HAS_MARKUPSAFE and HAS_JINJA2), reason="markupsafe/jinja2 not installed")
def test_jinja2_markupsafe_differential_and_uninstall():
    import jinja2
    import markupsafe

    class _CustomHtml:
        def __html__(self):
            return "<span>safe</span>"

    env = jinja2.Environment(autoescape=True)
    pre_tpl = env.from_string("<ul>{% for x in xs %}<li>{{ x }}</li>{% endfor %}</ul>")
    items = [
        "plain",
        "a & b < c > d \"e\" 'f'",
        "émoji 🚀 <script>alert('x')</script>",
        "\ud800<&\udfff",
        markupsafe.Markup("<b>already</b>"),
        _CustomHtml(),
        42,
        "",
        "z" * 4096 + "<&>",
    ]
    exp_pre = pre_tpl.render({"xs": items})
    orig_escape = markupsafe.escape
    exp_direct = [orig_escape(x) for x in items]

    with epona.install(enable_zig_jit=False) as rt:
        # Both pre-compiled and post-compiled templates must match bit-for-bit
        assert pre_tpl.render({"xs": items}) == exp_pre
        post_tpl = env.from_string("<ul>{% for x in xs %}<li>{{ x }}</li>{% endfor %}</ul>")
        assert post_tpl.render({"xs": items}) == exp_pre
        for x, exp in zip(items, exp_direct):
            got = markupsafe.escape(x)
            assert got == exp and type(got) is type(exp)
        st = rt.stats()
        assert st["tier1"]["hits"] > 0 or st["tier3"]["native_hits"] > 0

    assert markupsafe.escape is orig_escape


@pytest.mark.skipif(not HAS_DJANGO, reason="django not installed")
def test_django_html_escape_differential_and_uninstall():
    import django
    from django.conf import settings
    if not settings.configured:
        settings.configure(
            TEMPLATES=[{"BACKEND": "django.template.backends.django.DjangoTemplates"}],
        )
        django.setup()
    from django.template import Context, Template
    from django.utils import html as dhtml
    from django.utils.safestring import SafeString, mark_safe

    tpl = Template("{% for x in xs %}[{{ x|escape }}]{% endfor %}")
    items = ["plain", "a&b<c>d\"e'f", mark_safe("<b>safe</b>"), "日本語<tag>", "\ud800<&\udfff", 123]
    exp_render = tpl.render(Context({"xs": items}))
    orig_cond = dhtml.conditional_escape
    orig_esc = dhtml.escape
    exp_cond = [orig_cond(x) for x in items]
    exp_esc = [orig_esc(x) for x in items]

    with epona.install(enable_zig_jit=False) as rt:
        assert tpl.render(Context({"xs": items})) == exp_render
        for x, ec, ee in zip(items, exp_cond, exp_esc):
            gc = dhtml.conditional_escape(x)
            ge = dhtml.escape(x)
            assert gc == ec and type(gc) is type(ec)
            assert ge == ee and type(ge) is type(ee)
        # Ensure django.utils.html.escape still double-escapes SafeString
        assert str(dhtml.escape(SafeString("<b>"))) == "&lt;b&gt;"
        assert rt.stats()["tier1"]["hits"] > 0

    assert dhtml.conditional_escape is orig_cond
    assert dhtml.escape is orig_esc


@pytest.mark.skipif(not HAS_NETWORKX, reason="networkx not installed")
def test_networkx_differential_and_exceptions():
    import networkx as nx

    rng = random.Random(20261209)
    graphs = [
        nx.Graph(),
        nx.DiGraph(),
        nx.complete_graph(8),
        nx.erdos_renyi_graph(45, 0.12, seed=1),
        nx.erdos_renyi_graph(45, 0.12, seed=2, directed=True),
        nx.barabasi_albert_graph(50, 3, seed=3),
    ]
    # Add self-loop, isolated node, and mixed weights to ER graphs
    graphs[3].add_edge(0, 0, weight=5)
    graphs[3].add_node("isolated")
    for u, v, d in graphs[3].edges(data=True):
        d["weight"] = rng.randint(1, 25)
    for u, v, d in graphs[4].edges(data=True):
        d["weight"] = round(rng.uniform(0.5, 10.0), 3)
    # Add a hidden None-weight edge
    graphs[5].add_edge(0, 1, weight=None)
    for u, v, d in graphs[5].edges(data=True):
        if "weight" not in d:
            d["weight"] = rng.randint(1, 10)

    # Collect stock baselines BEFORE installing Epona
    baselines = []
    for G in graphs:
        n = len(G)
        b_all = nx.betweenness_centrality(G)
        b_raw = nx.betweenness_centrality(G, normalized=False, endpoints=True)
        b_k = nx.betweenness_centrality(G, k=min(7, n), seed=42) if n > 0 else {}
        b_k_ep = nx.betweenness_centrality(G, k=min(7, n), endpoints=True, seed=42) if n > 0 else {}
        tri = nx.triangles(G) if not G.is_directed() else None
        tri_one = nx.triangles(G, next(iter(G))) if (not G.is_directed() and n > 0) else None
        dijk = nx.single_source_dijkstra_path_length(G, next(iter(G))) if n > 0 else None
        dijk_cut = nx.single_source_dijkstra_path_length(G, next(iter(G)), cutoff=15) if n > 0 else None
        baselines.append((b_all, b_raw, b_k, b_k_ep, tri, tri_one, dijk, dijk_cut))

    orig_bc = nx.betweenness_centrality
    orig_tri = nx.triangles
    orig_dijk = nx.single_source_dijkstra_path_length

    with epona.install(enable_zig_jit=False) as rt:
        for G, (b_all, b_raw, b_k, b_k_ep, tri, tri_one, dijk, dijk_cut) in zip(graphs, baselines):
            n = len(G)
            g_all = nx.betweenness_centrality(G)
            assert set(g_all) == set(b_all)
            for k_node in b_all:
                assert math.isclose(g_all[k_node], b_all[k_node], rel_tol=1e-11, abs_tol=1e-12)

            g_raw = nx.betweenness_centrality(G, normalized=False, endpoints=True)
            for k_node in b_raw:
                assert math.isclose(g_raw[k_node], b_raw[k_node], rel_tol=1e-11, abs_tol=1e-12)

            if n > 0:
                g_k = nx.betweenness_centrality(G, k=min(7, n), seed=42)
                for k_node in b_k:
                    if math.isnan(b_k[k_node]):
                        assert math.isnan(g_k[k_node])
                    else:
                        assert math.isclose(g_k[k_node], b_k[k_node], rel_tol=1e-11, abs_tol=1e-12)

                g_k_ep = nx.betweenness_centrality(G, k=min(7, n), endpoints=True, seed=42)
                for k_node in b_k_ep:
                    assert math.isclose(g_k_ep[k_node], b_k_ep[k_node], rel_tol=1e-11, abs_tol=1e-12)

                first = next(iter(G))
                g_dijk = nx.single_source_dijkstra_path_length(G, first)
                assert g_dijk.keys() == dijk.keys()
                for k_node in dijk:
                    assert math.isclose(g_dijk[k_node], dijk[k_node], rel_tol=1e-12, abs_tol=1e-12)
                    assert type(g_dijk[k_node]) is type(dijk[k_node])

                g_cut = nx.single_source_dijkstra_path_length(G, first, cutoff=15)
                assert g_cut.keys() == dijk_cut.keys()

            if not G.is_directed():
                assert nx.triangles(G) == tri
                if n > 0:
                    assert nx.triangles(G, next(iter(G))) == tri_one

        # Exception parity
        with pytest.raises(nx.NetworkXNotImplemented):
            nx.triangles(graphs[1])
        with pytest.raises(nx.NodeNotFound):
            nx.single_source_dijkstra_path_length(graphs[2], "not_in_graph")
        neg = nx.Graph()
        neg.add_edge(0, 1, weight=-3)
        with pytest.raises(ValueError):
            nx.single_source_dijkstra_path_length(neg, 0)

        st = rt.stats()["tier1"]
        assert st["by_kernel_hits"].get("networkx.betweenness_centrality", 0) >= 10
        assert st["by_kernel_hits"].get("networkx.triangles", 0) >= 4
        assert st["by_kernel_hits"].get("networkx.single_source_dijkstra_path_length", 0) >= 4

    assert nx.betweenness_centrality is orig_bc
    assert nx.triangles is orig_tri
    assert nx.single_source_dijkstra_path_length is orig_dijk
