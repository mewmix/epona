"""Tests for CPython 3.12 PEP 523 eval-frame hook, refcounts, PIC, and watchers."""

from __future__ import annotations

import gc
import sys

import pytest

import zigaccel
from zigaccel.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, core, hook

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_eval_hook_refcount_neutrality():
    def sum_loop(xs):
        s = 0
        for x in xs:
            s += x
        return s

    xs = [1, 2, 3, 4, 5, 6, 7, 8]
    gc.collect()
    rc_xs_before = sys.getrefcount(xs)
    rc_fn_before = sys.getrefcount(sum_loop)

    with zigaccel.install(hot_threshold=4, loop_threshold=2):
        for _ in range(20000):
            assert sum_loop(xs) == 36
        # Trigger fallback via arbitrary precision int
        assert sum_loop([1, 2, 10**30]) == 10**30 + 3
        st = hook.code_stats(sum_loop.__code__)
        assert st["hits"] >= 19998
        assert st["guard_fails"] == 1

    gc.collect()
    assert sys.getrefcount(xs) == rc_xs_before
    assert sys.getrefcount(sum_loop) == rc_fn_before


def test_polymorphic_inline_cache_int_and_float():
    def poly_scale(x, n):
        acc = x
        for _ in range(n):
            acc = acc + x
        return acc

    with zigaccel.install(hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            assert poly_scale(3, 10) == 33
            assert type(poly_scale(3, 10)) is int
        for _ in range(5):
            assert poly_scale(1.5, 10) == 16.5
            assert type(poly_scale(1.5, 10)) is float
        st = hook.code_stats(poly_scale.__code__)
        assert st["pic_count"] == 2
        assert st["hits"] >= 8
        # Third unsupported type falls back cleanly without breaking
        assert poly_scale("a", 3) == "aaaa"


def test_fine_grained_global_watcher_invalidation():
    ns = {"FACTOR": 2, "UNRELATED": 0}
    exec(
        "def scale_it(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i * FACTOR\n"
        "    return s\n",
        ns,
    )
    fn = ns["scale_it"]

    with zigaccel.install(hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            assert fn(100) == sum(i * 2 for i in range(100))
        inv_before = hook.get_stats()["invalidations"]
        # Mutating an unrelated module global MUST NOT trigger spurious invalidation
        ns["UNRELATED"] = 999
        assert fn(100) == sum(i * 2 for i in range(100))
        assert hook.get_stats()["invalidations"] == inv_before

        # Mutating watched global FACTOR MUST immediately invalidate and preserve exact semantics!
        ns["FACTOR"] = 5
        assert fn(100) == sum(i * 5 for i in range(100))
        assert hook.get_stats()["invalidations"] > inv_before


def test_closure_cell_mutation_guard():
    def make_linear(m, b):
        def f(x):
            return m * x + b

        def update(new_m, new_b):
            nonlocal m, b
            m = new_m
            b = new_b

        return f, update

    f, update = make_linear(3, 7)
    with zigaccel.install(hot_threshold=4, loop_threshold=2):
        for _ in range(10):
            assert f(10) == 37
        update(10, -5)
        assert f(10) == 95
        for _ in range(10):
            assert f(4) == 35


def test_compact_cold_metadata_and_telemetry_levels():
    sizes = hook.meta_sizes()
    assert sizes["code_meta_bytes"] <= 32
    assert sizes["spec_state_bytes"] < 512

    # Statically ineligible code shapes (varargs, generator) should not crash or allocate SpecState
    def with_varargs(*args):
        return len(args)

    def gen_fn(n):
        for i in range(n):
            yield i

    def add_one(x):
        return x + 1

    # telemetry_level=0: fast path skips counter increments while still executing natively
    with zigaccel.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=0):
        assert with_varargs(1, 2, 3) == 3
        assert list(gen_fn(3)) == [0, 1, 2]
        for _ in range(10):
            assert add_one(41) == 42
        st0 = hook.code_stats(add_one.__code__)
        assert st0["state"] == 1
        assert st0["hits"] == 0
        assert st0["total_native_ns"] == 0

    # telemetry_level=1 (default): counters enabled, zero timing
    with zigaccel.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=1):
        for _ in range(10):
            assert add_one(41) == 42
        st1 = hook.code_stats(add_one.__code__)
        assert st1["hits"] >= 5
        assert st1["total_native_ns"] == 0

    # telemetry_level=2 (sampled timing: 1 in 64)
    with zigaccel.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=2):
        for _ in range(150):
            assert add_one(41) == 42
        st2 = hook.code_stats(add_one.__code__)
        assert st2["hits"] >= 140
        assert st2["total_native_ns"] > 0

    # telemetry_level=3 (detailed timing: every native hit)
    with zigaccel.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=3):
        for _ in range(20):
            assert add_one(41) == 42
        st3 = hook.code_stats(add_one.__code__)
        assert st3["hits"] >= 15
        assert st3["total_native_ns"] > 0

