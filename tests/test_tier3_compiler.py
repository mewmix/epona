"""Tests for Tier 3 automatic hot-path specialization, fusion, recursion, and disk cache."""

from __future__ import annotations

import math

import pytest

import zigaccel
from zigaccel.config import AccelConfig
from zigaccel.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_tier3_automatic_loops_fusion_and_arrays(tmp_path):
    def leibniz(n):
        s = 0.0
        sign = 1.0
        for i in range(n):
            s += sign / (2.0 * i + 1.0)
            sign = -sign
        return 4.0 * s

    def fused_comp(xs):
        return sum([x * 3 - 1 for x in xs if x > 0])

    def sieve(n):
        if n < 2:
            return 0
        arr = [1] * n
        arr[0] = 0
        arr[1] = 0
        p = 2
        while p * p < n:
            if arr[p]:
                j = p * p
                while j < n:
                    arr[j] = 0
                    j += p
            p += 1
        return sum(arr)

    def dot_zip(xs, ys):
        acc = 0.0
        for a, b in zip(xs, ys):
            acc += a * b
        return acc

    def ascii_scan(text):
        cnt = 0
        for ch in text:
            if "a" <= ch <= "z":
                cnt += ord(ch)
        return cnt

    def fib(n):
        if n < 2:
            return n
        return fib(n - 1) + fib(n - 2)

    xs = [float(i - 50) for i in range(100)]
    ints = list(range(-50, 50))
    ys = [float(i) * 0.5 for i in range(100)]
    ref = (
        leibniz(1000),
        fused_comp(ints),
        sieve(2000),
        dot_zip(xs, ys),
        ascii_scan("Hello World 123 abcXYZ!"),
        fib(15),
    )

    cfg = AccelConfig(cache_dir=tmp_path / "cache", hot_threshold=4, loop_threshold=2)
    with zigaccel.AcceleratorRuntime(cfg) as rt:
        for _ in range(5):
            assert leibniz(1000) == ref[0]
            assert fused_comp(ints) == ref[1]
            assert sieve(2000) == ref[2]
            assert dot_zip(xs, ys) == ref[3]
            assert ascii_scan("Hello World 123 abcXYZ!") == ref[4]
            assert fib(15) == ref[5]

        st = rt.stats()["tier3"]
        assert st["zig_compiled"] >= 5
        assert zigaccel.hook.code_stats(dot_zip.__code__)["hits"] > 0
        fused_recs = [f for f in st["functions"] if f["qualname"].endswith("fused_comp")]
        assert fused_recs and "fusion:elim_intermediate_list" in fused_recs[0]["optimizations"]

    # Second fresh runtime against the SAME disk cache should get 100% cache hits!
    with zigaccel.AcceleratorRuntime(cfg) as rt2:
        for _ in range(4):
            assert leibniz(1000) == ref[0]
            assert sieve(2000) == ref[2]
        st2 = rt2.stats()["tier3"]
        assert st2["cache_hits"] >= 2
        assert st2["cache_misses"] == 0


def test_tier3_analyze_diagnostics():
    def good_fn(n):
        s = 0.0
        for i in range(1, n):
            s += math.sqrt(i)
        return s

    def bad_fn(d):
        d["k"] = 1
        return d

    rep_good = zigaccel.analyze(good_fn, 100)
    assert rep_good["eligible"] is True
    assert rep_good["return_type"] == "f64"
    assert rep_good["gil_free"] is False  # mutable math module attribute

    rep_bad = zigaccel.analyze(bad_fn, {"a": 1})
    assert rep_bad["eligible"] is False
    assert "reason" in rep_bad


@pytest.mark.parametrize("container", [list, tuple])
def test_streaming_early_exit_and_element_guard(container):
    def first_negative(values):
        for x in values:
            if x < 0.:
                return x
        return 0.

    # The unused tail must not force guard failure or eager conversion.
    xs = container([-1.] + [2.] * 30 + [object()])
    with zigaccel.install(loop_threshold=1):
        assert first_negative(xs) == -1.
        assert zigaccel.hook.code_stats(first_negative.__code__)["hits"] > 0
        with pytest.raises(TypeError):
            first_negative(container([1.] * 30 + [object()]))


def test_early_cache_load_needs_neither_zig_nor_lifting(tmp_path, monkeypatch):
    from zigaccel.tier3 import compiler, lifter

    def triangle(n):
        result = 0
        for i in range(n):
            result += i
        return result

    config = AccelConfig(cache_dir=tmp_path, loop_threshold=1)
    with zigaccel.AcceleratorRuntime(config):
        assert triangle(100) == 4950
        assert zigaccel.hook.code_stats(triangle.__code__)["hits"] == 1

    def unexpected(*args, **kwargs):
        raise AssertionError("warm manifest path performed compiler work")

    monkeypatch.setattr(compiler, "find_zig_executable", unexpected)
    monkeypatch.setattr(lifter, "lift_code_to_ir", unexpected)
    with zigaccel.AcceleratorRuntime(config) as rt:
        assert triangle(101) == 5050
        assert zigaccel.hook.code_stats(triangle.__code__)["hits"] == 1
        assert any(f["qualname"].endswith("triangle") and f["cache_hit"]
                   for f in rt.stats()["tier3"]["functions"])
