"""Transparent, compiler-free Tier 1 hooks for Jinja2/MarkupSafe, Django HTML, and NetworkX.

All hooks are lazy and zero-import: neither `markupsafe`, `jinja2`, `django`,
nor `networkx` are imported unless the user's application imports them.
Every hook preserves exact return types, edge-case exceptions, and conservative
fallback semantics.
"""

from __future__ import annotations

import builtins
import sys

from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, HOOK_AVAILABLE, core, hook
from epona.tier1.registry import KernelRegistry


def _wraps(orig: Any) -> Any:
    def _dec(fn: Any) -> Any:
        for attr in ("__module__", "__name__", "__qualname__", "__doc__", "__annotations__"):
            try:
                val = getattr(orig, attr)
            except AttributeError:
                continue
            try:
                setattr(fn, attr, val)
            except (AttributeError, TypeError):
                pass
        try:
            fn.__wrapped__ = orig
        except (AttributeError, TypeError):
            pass
        return fn
    return _dec


def register_app_hooks(registry: KernelRegistry) -> None:
    """Register zero-import lazy hooks for MarkupSafe/Jinja2, Django HTML, and NetworkX."""
    if not CORE_AVAILABLE or not hasattr(core, "make_html_escaper"):
        return

    saved: list[tuple[Any, str, Any, Any]] = []
    hits = registry._telemetry.tier1_hits
    fallbacks = registry._telemetry.tier1_fallbacks
    providers = registry._telemetry.tier1_stat_providers
    sentinel = GUARD_FALLBACK

    def _patch(owner: Any, attr: str, replacement: Any) -> Any:
        orig = getattr(owner, attr)
        if getattr(orig, "__epona_app_patched__", False):
            return getattr(orig, "__epona_original__", orig)
        try:
            setattr(replacement, "__epona_app_patched__", True)
            setattr(replacement, "__epona_original__", orig)
        except AttributeError:
            pass
        saved.append((owner, attr, orig, replacement))
        setattr(owner, attr, replacement)
        return orig

    # ------------------------------------------------------------------
    # 1. MarkupSafe / Jinja2 SIMD HTML Escape
    # ------------------------------------------------------------------
    ms_state: dict[str, Any] = {}

    def _hook_markupsafe(mod: Any) -> None:
        if "escaper" in ms_state:
            return
        Markup = getattr(mod, "Markup", None)
        orig_escape = getattr(mod, "escape", None)
        if (
            Markup is None
            or orig_escape is None
            or not isinstance(Markup, type)
            or not issubclass(Markup, str)
            or Markup.__init__ is not object.__init__
        ):
            return
        escaper = core.make_html_escaper(Markup, 0, True, orig_escape)
        ms_state["escaper"] = escaper
        ms_state["orig"] = orig_escape
        providers.append(("markupsafe.escape", escaper))
        _patch(mod, "escape", escaper)

        # Also attach a direct C-ABI capsule onto orig_escape.__code__ so
        # already-compiled Jinja2 templates (which captured `markupsafe.escape`
        # before epona.install()) dispatch straight to Zig SIMD via vectorcall.
        if HOOK_AVAILABLE and hasattr(orig_escape, "__code__"):
            try:
                cap = core.make_html_escape_capsule(Markup, 0, True)
                hook.attach_native_capsule(
                    orig_escape.__code__,
                    cap,
                    orig_escape.__globals__,
                    builtins.__dict__,
                    watched_types=(Markup,) if sys.version_info >= (3, 12) else None,
                )
            except Exception:
                pass

        for jname in ("jinja2.runtime", "jinja2.filters"):
            jmod = sys.modules.get(jname)
            if jmod is not None and getattr(jmod, "escape", None) is orig_escape:
                _patch(jmod, "escape", escaper)

    def _hook_jinja2_sub(mod: Any) -> None:
        ms = sys.modules.get("markupsafe")
        if ms is not None and "escaper" not in ms_state:
            _hook_markupsafe(ms)
        escaper = ms_state.get("escaper")
        orig = ms_state.get("orig")
        if escaper is not None and getattr(mod, "escape", None) is orig:
            _patch(mod, "escape", escaper)

    # ------------------------------------------------------------------
    # 2. Django SIMD HTML Escape & conditional_escape
    # ------------------------------------------------------------------
    dj_state: dict[str, Any] = {}

    def _hook_django_html(mod: Any) -> None:
        if "cond_escaper" in dj_state:
            return
        ss_mod = sys.modules.get("django.utils.safestring")
        SafeString = getattr(ss_mod, "SafeString", None) if ss_mod is not None else None
        if SafeString is None:
            SafeString = getattr(mod, "SafeString", None)
        orig_cond = getattr(mod, "conditional_escape", None)
        orig_esc = getattr(mod, "escape", None)
        if (
            SafeString is None
            or not isinstance(SafeString, type)
            or not issubclass(SafeString, str)
            or SafeString.__init__ is not object.__init__
        ):
            return

        if orig_cond is not None:
            cond_escaper = core.make_html_escaper(SafeString, 1, True, orig_cond)
            dj_state["cond_escaper"] = cond_escaper
            dj_state["orig_cond"] = orig_cond
            providers.append(("django.conditional_escape", cond_escaper))
            _patch(mod, "conditional_escape", cond_escaper)
            if HOOK_AVAILABLE and hasattr(orig_cond, "__code__"):
                try:
                    cap = core.make_html_escape_capsule(SafeString, 1, True)
                    hook.attach_native_capsule(
                        orig_cond.__code__,
                        cap,
                        orig_cond.__globals__,
                        builtins.__dict__,
                        watched_types=(SafeString,) if sys.version_info >= (3, 12) else None,
                    )
                except Exception:
                    pass
            # Patch django.template.base and django.template.defaultfilters if loaded
            for dname in ("django.template.base", "django.template.defaultfilters"):
                dmod = sys.modules.get(dname)
                if dmod is not None and getattr(dmod, "conditional_escape", None) is orig_cond:
                    _patch(dmod, "conditional_escape", cond_escaper)

        if orig_esc is not None:
            # Django's escape() always escapes even SafeString -> passthrough_self=False
            esc_escaper = core.make_html_escaper(SafeString, 1, False, orig_esc)
            dj_state["esc_escaper"] = esc_escaper
            dj_state["orig_esc"] = orig_esc
            providers.append(("django.escape", esc_escaper))
            _patch(mod, "escape", esc_escaper)

    def _hook_django_template_sub(mod: Any) -> None:
        dh = sys.modules.get("django.utils.html")
        if dh is not None and "cond_escaper" not in dj_state:
            _hook_django_html(dh)
        ce = dj_state.get("cond_escaper")
        oc = dj_state.get("orig_cond")
        if ce is not None and getattr(mod, "conditional_escape", None) is oc:
            _patch(mod, "conditional_escape", ce)

    # ------------------------------------------------------------------
    # 3. NetworkX CSR Graph Kernels
    # ------------------------------------------------------------------
    nx_wrappers: dict[str, Any] = {}
    try_nx_bc = core.try_nx_betweenness_unweighted
    try_nx_tri = core.try_nx_triangles
    try_nx_dijk = core.try_nx_dijkstra_length

    def _get_nx_types() -> tuple[Any, Any] | None:
        nx = sys.modules.get("networkx")
        if nx is None:
            return None
        G_cls = getattr(nx, "Graph", None)
        DG_cls = getattr(nx, "DiGraph", None)
        if G_cls is None or DG_cls is None:
            return None
        return G_cls, DG_cls

    def _nx_native_dispatch_allowed() -> bool:
        nx = sys.modules.get("networkx")
        priorities = getattr(getattr(nx, "config", None), "backend_priority", None)
        # A configured backend must retain NetworkX's own dispatch semantics.
        return not getattr(priorities, "algos", priorities)

    def _hook_nx_betweenness(mod: Any) -> None:
        orig_bc = getattr(mod, "betweenness_centrality", None)
        if orig_bc is None or getattr(orig_bc, "__epona_app_patched__", False):
            return
        from networkx.utils.misc import create_py_random_state

        @_wraps(orig_bc)
        def _bc_fast(
            G: Any,
            k: Any = None,
            normalized: bool = True,
            weight: Any = None,
            endpoints: bool = False,
            seed: Any = None,
            *,
            backend: Any = None,
            **backend_kwargs: Any,
        ) -> Any:
            if backend is not None or backend_kwargs:
                fallbacks["networkx.betweenness_centrality"] += 1
                return orig_bc(G, k=k, normalized=normalized, weight=weight, endpoints=endpoints,
                               seed=seed, backend=backend, **backend_kwargs)
            if (weight is None and type(normalized) is bool and type(endpoints) is bool
                    and (k is None or (type(k) is int and k > 0))
                    and (seed is None or type(seed) is int)
                    and _nx_native_dispatch_allowed()):
                nt = _get_nx_types()
                if nt is not None:
                    G_cls, DG_cls = nt
                    gt = type(G)
                    if gt is G_cls or gt is DG_cls:
                        adj = G._adj
                        n = len(adj)
                        if k is None or k == n:
                            sources = None
                        elif type(k) is int and 0 < k < n and type(seed) is int:
                            rng = create_py_random_state(seed)
                            sources = rng.sample(list(adj.keys()), k)
                        else:
                            sources = sentinel
                        if sources is not sentinel:
                            res = try_nx_bc(adj, sources, gt is DG_cls, normalized, endpoints)
                            if res is not sentinel:
                                hits["networkx.betweenness_centrality"] += 1
                                return res
            fallbacks["networkx.betweenness_centrality"] += 1
            return orig_bc(G, k=k, normalized=normalized, weight=weight, endpoints=endpoints, seed=seed)

        _patch(mod, "betweenness_centrality", _bc_fast)
        nx_wrappers["betweenness_centrality"] = _bc_fast
        _propagate_nx_wrappers()

    def _hook_nx_cluster(mod: Any) -> None:
        orig_tri = getattr(mod, "triangles", None)
        if orig_tri is None or getattr(orig_tri, "__epona_app_patched__", False):
            return

        @_wraps(orig_tri)
        def _triangles_fast(G: Any, nodes: Any = None, *, backend: Any = None,
                            **backend_kwargs: Any) -> Any:
            if backend is not None or backend_kwargs:
                fallbacks["networkx.triangles"] += 1
                return orig_tri(G, nodes=nodes, backend=backend, **backend_kwargs)
            nt = _get_nx_types()
            if _nx_native_dispatch_allowed() and nt is not None and type(G) is nt[0]:
                res = try_nx_tri(G._adj, nodes)
                if res is not sentinel:
                    hits["networkx.triangles"] += 1
                    return res
            fallbacks["networkx.triangles"] += 1
            return orig_tri(G, nodes=nodes)

        _patch(mod, "triangles", _triangles_fast)
        nx_wrappers["triangles"] = _triangles_fast
        _propagate_nx_wrappers()

    def _hook_nx_weighted(mod: Any) -> None:
        orig_dijk = getattr(mod, "single_source_dijkstra_path_length", None)
        if orig_dijk is None or getattr(orig_dijk, "__epona_app_patched__", False):
            return

        @_wraps(orig_dijk)
        def _dijkstra_len_fast(
            G: Any,
            source: Any,
            cutoff: Any = None,
            weight: Any = "weight",
            *,
            backend: Any = None,
            **backend_kwargs: Any,
        ) -> Any:
            if backend is not None or backend_kwargs:
                fallbacks["networkx.single_source_dijkstra_path_length"] += 1
                return orig_dijk(G, source, cutoff=cutoff, weight=weight,
                                 backend=backend, **backend_kwargs)
            if type(weight) is str and _nx_native_dispatch_allowed():
                nt = _get_nx_types()
                if nt is not None:
                    gt = type(G)
                    if gt is nt[0] or gt is nt[1]:
                        adj = G._adj
                        if source in adj:
                            res = try_nx_dijk(adj, source, cutoff, weight)
                            if res is not sentinel:
                                hits["networkx.single_source_dijkstra_path_length"] += 1
                                return res
            fallbacks["networkx.single_source_dijkstra_path_length"] += 1
            return orig_dijk(G, source, cutoff=cutoff, weight=weight)

        _patch(mod, "single_source_dijkstra_path_length", _dijkstra_len_fast)
        nx_wrappers["single_source_dijkstra_path_length"] = _dijkstra_len_fast
        _propagate_nx_wrappers()

    try_nx_lp = getattr(core, "try_nx_link_prediction", None)

    def _hook_nx_link_prediction(mod: Any) -> None:
        if try_nx_lp is None:
            return
        for fname, kind in (("jaccard_coefficient", 0), ("preferential_attachment", 1)):
            orig_fn = getattr(mod, fname, None)
            if orig_fn is None or getattr(orig_fn, "__epona_app_patched__", False):
                continue
            metric_name = f"networkx.{fname}"

            def _make_lp_wrapper(orig: Any, k: int, mname: str) -> Any:
                @_wraps(orig)
                def _lp_fast(
                    G: Any,
                    ebunch: Any = None,
                    *,
                    backend: Any = None,
                    **backend_kwargs: Any,
                ) -> Any:
                    if backend is not None or backend_kwargs:
                        fallbacks[mname] += 1
                        return orig(G, ebunch=ebunch, backend=backend, **backend_kwargs)
                    if ebunch is not None and _nx_native_dispatch_allowed():
                        nt = _get_nx_types()
                        if nt is not None and type(G) is nt[0]:
                            res = try_nx_lp(G._adj, ebunch, k)
                            if res is not sentinel:
                                hits[mname] += 1
                                return res
                    fallbacks[mname] += 1
                    return orig(G, ebunch=ebunch)

                return _lp_fast

            wrapper = _make_lp_wrapper(orig_fn, kind, metric_name)
            _patch(mod, fname, wrapper)
            nx_wrappers[fname] = wrapper
        _propagate_nx_wrappers()

    def _propagate_nx_wrappers(_mod: Any = None) -> None:
        targets = (
            "networkx",
            "networkx.algorithms",
            "networkx.algorithms.centrality",
            "networkx.algorithms.shortest_paths",
            "networkx.algorithms.link_prediction",
        )
        for tname in targets:
            tmod = sys.modules.get(tname)
            if tmod is None:
                continue
            for attr, wrapper in nx_wrappers.items():
                if getattr(tmod, attr, None) is getattr(wrapper, "__wrapped__", None):
                    _patch(tmod, attr, wrapper)

    # ------------------------------------------------------------------
    # 4. Guarded Dataclass asdict (CPython 3.12 vectorcall fast path)
    # ------------------------------------------------------------------
    dc_state: dict[str, Any] = {}
    _expected_dc_atomic = frozenset({
        type(None),
        type(NotImplemented),
        bool,
        type(len),
        bytes,
        type((lambda: None).__code__),
        complex,
        type(...),
        float,
        type(lambda: None),
        int,
        property,
        range,
        str,
        type,
    })

    class _DcStatsProvider:
        __slots__ = ()

        def stats(self) -> tuple[int, int]:
            return hook._dc_asdict_stats()

    def _hook_dataclasses(mod: Any) -> None:
        if dc_state.get("installed"):
            return
        if not (HOOK_AVAILABLE and hasattr(hook, "_install_dc_asdict")):
            return
        asdict_fn = getattr(mod, "asdict", None)
        inner_fn = getattr(mod, "_asdict_inner", None)
        field_cls = getattr(mod, "Field", None)
        field_marker = getattr(mod, "_FIELD", None)
        atomic_types = getattr(mod, "_ATOMIC_TYPES", None)
        if (
            asdict_fn is None
            or inner_fn is None
            or field_cls is None
            or field_marker is None
            or atomic_types != _expected_dc_atomic
        ):
            return
        if hook._install_dc_asdict(asdict_fn, inner_fn, field_cls, field_marker, builtins.__dict__):
            dc_state["installed"] = True
            if not any(n == "dataclasses.asdict" for n, _ in providers):
                providers.append(("dataclasses.asdict", _DcStatsProvider()))

    # ------------------------------------------------------------------
    # 5. Guarded csv.DictReader.__next__ (CPython 3.12 vectorcall fast path)
    # ------------------------------------------------------------------
    csv_state: dict[str, Any] = {}

    class _CsvStatsProvider:
        __slots__ = ()

        def stats(self) -> tuple[int, int]:
            return hook._csv_dictreader_stats()

    def _hook_csv(mod: Any) -> None:
        if csv_state.get("installed"):
            return
        if not (HOOK_AVAILABLE and hasattr(hook, "_install_csv_dictreader")):
            return
        dr_cls = getattr(mod, "DictReader", None)
        next_fn = getattr(dr_cls, "__next__", None) if dr_cls is not None else None
        if dr_cls is None or next_fn is None:
            return
        if hook._install_csv_dictreader(dr_cls, next_fn, builtins.__dict__):
            csv_state["installed"] = True
            if not any(n == "csv.DictReader.__next__" for n, _ in providers):
                providers.append(("csv.DictReader.__next__", _CsvStatsProvider()))

    # ------------------------------------------------------------------
    # 6. Exact dyadic u256 statistics._ss (accelerates stdev/variance/pstdev/pvariance)
    # ------------------------------------------------------------------
    try_exact_ss = getattr(core, "try_exact_float_ss", None)

    def _hook_statistics(mod: Any) -> None:
        if try_exact_ss is None:
            return
        orig_ss = getattr(mod, "_ss", None)
        Fraction = getattr(mod, "Fraction", None)
        if orig_ss is None or Fraction is None or getattr(orig_ss, "__epona_app_patched__", False):
            return

        @_wraps(orig_ss)
        def _ss_fast(data: Any, c: Any = None) -> Any:
            if c is None and (type(data) is list or type(data) is tuple):
                res = try_exact_ss(data)
                if res is not sentinel:
                    num, sx, e0, n = res
                    if e0 < 0:
                        shift = -e0
                        ssd = Fraction(num, n << (shift * 2))
                        mean_f = Fraction(sx, n << shift)
                    elif e0 > 0:
                        ssd = Fraction(num << (e0 * 2), n)
                        mean_f = Fraction(sx << e0, n)
                    else:
                        ssd = Fraction(num, n)
                        mean_f = Fraction(sx, n)
                    hits["statistics._ss"] += 1
                    return (float, ssd, mean_f, n)
            fallbacks["statistics._ss"] += 1
            return orig_ss(data, c)

        _patch(mod, "_ss", _ss_fast)

    def _uninstall_app_hooks() -> None:
        if dc_state.get("installed") and HOOK_AVAILABLE and hasattr(hook, "_uninstall_dc_asdict"):
            try:
                hook._uninstall_dc_asdict()
            except Exception:
                pass
        if csv_state.get("installed") and HOOK_AVAILABLE and hasattr(hook, "_uninstall_csv_dictreader"):
            try:
                hook._uninstall_csv_dictreader()
            except Exception:
                pass
        for owner, attr, orig, replacement in reversed(saved):
            try:
                if getattr(owner, attr, None) is replacement:
                    setattr(owner, attr, orig)
            except (AttributeError, TypeError):
                pass
        saved.clear()
        ms_state.clear()
        dj_state.clear()
        nx_wrappers.clear()
        dc_state.clear()
        csv_state.clear()

    registry.register_module_hook("markupsafe", _hook_markupsafe)
    registry.register_module_hook("jinja2.runtime", _hook_jinja2_sub)
    registry.register_module_hook("jinja2.filters", _hook_jinja2_sub)
    registry.register_module_hook("django.utils.html", _hook_django_html)
    registry.register_module_hook("django.template.base", _hook_django_template_sub)
    registry.register_module_hook("django.template.defaultfilters", _hook_django_template_sub)
    registry.register_module_hook("networkx.algorithms.centrality.betweenness", _hook_nx_betweenness)
    registry.register_module_hook("networkx.algorithms.cluster", _hook_nx_cluster)
    registry.register_module_hook("networkx.algorithms.shortest_paths.weighted", _hook_nx_weighted)
    registry.register_module_hook("networkx.algorithms.link_prediction", _hook_nx_link_prediction)
    registry.register_module_hook("networkx", _propagate_nx_wrappers)
    registry.register_module_hook("dataclasses", _hook_dataclasses)
    registry.register_module_hook("csv", _hook_csv)
    registry.register_module_hook("statistics", _hook_statistics)
    registry.register_uninstall_hook(_uninstall_app_hooks)
