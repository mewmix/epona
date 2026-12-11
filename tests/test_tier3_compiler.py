"""Tests for Tier 3 automatic hot-path specialization, fusion, recursion, and disk cache."""

from __future__ import annotations

import math
import sys

import pytest

import epona
from epona.config import AccelConfig
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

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
    with epona.AcceleratorRuntime(cfg) as rt:
        for _ in range(5):
            assert leibniz(1000) == ref[0]
            assert fused_comp(ints) == ref[1]
            assert sieve(2000) == ref[2]
            assert dot_zip(xs, ys) == ref[3]
            assert ascii_scan("Hello World 123 abcXYZ!") == ref[4]
            assert fib(15) == ref[5]

        st = rt.stats()["tier3"]
        has_pep709 = sys.version_info >= (3, 12)
        assert st["zig_compiled"] + st["kernel_matches"] == (6 if has_pep709 else 5)
        assert st["kernel_matches"] >= (2 if has_pep709 else 1)
        assert epona.hook.code_stats(dot_zip.__code__)["hits"] > 0
        if has_pep709:
            fused_recs = [f for f in st["functions"] if f["qualname"].endswith("fused_comp")]
            assert fused_recs and "fusion:elim_intermediate_list" in fused_recs[0]["optimizations"]

    # Second fresh runtime against the SAME disk cache should get 100% cache hits!
    with epona.AcceleratorRuntime(cfg) as rt2:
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

    rep_good = epona.analyze(good_fn, 100)
    assert rep_good["eligible"] is True
    assert rep_good["return_type"] == "f64"
    assert rep_good["gil_free"] is False  # mutable math module attribute

    rep_bad = epona.analyze(bad_fn, {"a": 1})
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
    with epona.install(loop_threshold=1):
        assert first_negative(xs) == -1.
        assert epona.hook.code_stats(first_negative.__code__)["hits"] > 0
        with pytest.raises(TypeError):
            first_negative(container([1.] * 30 + [object()]))


def test_early_cache_load_needs_neither_zig_nor_lifting(tmp_path, monkeypatch):
    from epona.tier3 import compiler, lifter

    def bitwise_sum(n):
        result = 0
        for i in range(n):
            result += i ^ 1
        return result

    config = AccelConfig(cache_dir=tmp_path, loop_threshold=1)
    with epona.AcceleratorRuntime(config):
        assert bitwise_sum(100) == 4950
        assert epona.hook.code_stats(bitwise_sum.__code__)["hits"] == 1

    def unexpected(*args, **kwargs):
        raise AssertionError("warm manifest path performed compiler work")

    monkeypatch.setattr(compiler, "find_zig_executable", unexpected)
    monkeypatch.setattr(lifter, "lift_code_to_ir", unexpected)
    with epona.AcceleratorRuntime(config) as rt:
        assert bitwise_sum(101) == 5051
        assert epona.hook.code_stats(bitwise_sum.__code__)["hits"] == 1
        assert any(f["qualname"].endswith("bitwise_sum") and f["cache_hit"]
                   for f in rt.stats()["tier3"]["functions"])


def test_structural_precompiled_kernel_families_compiler_free():
    """All verified structural kernel families must match and execute natively with enable_zig_jit=False."""
    def sum_builtin(xs):
        return sum(xs)

    def sum_loop_i(xs):
        s = 0
        for x in xs:
            s += x
        return s

    def sum_loop_f(xs):
        s = 0.0
        for x in xs:
            s += x
        return s

    def dot_i(xs, ys):
        acc = 0
        for a, b in zip(xs, ys):
            acc += a * b
        return acc

    def dot_f(xs, ys):
        acc = 0.0
        for a, b in zip(xs, ys):
            acc += a * b
        return acc

    def fused_affine_i(xs):
        return sum([x * 3 - 1 for x in xs if x > 0])

    def first_neg(xs):
        for i, x in enumerate(xs):
            if x < 0:
                return i
        return -1

    def count_pos(xs):
        c = 0
        for x in xs:
            if x > 0:
                c += 1
        return c

    def count_byte(data, needle):
        c = 0
        for b in data:
            if b == needle:
                c += 1
        return c

    # Non-matching function with extra computation MUST NOT falsely match a kernel
    def sum_plus_extra(xs):
        s = 0
        for x in xs:
            s += x
        return s + 1

    ints = list(range(-50, 150))
    floats = [float(i) * 0.25 for i in range(-50, 150)]
    data = bytes(range(256)) * 8

    # Compute exact left-to-right float sum reference in stock Python
    ref_sum_f = sum_loop_f(floats)
    ref_dot_f = dot_f(floats, floats)

    with epona.install(
        enable_tier1=False, enable_tier2=False, enable_zig_jit=False, enable_ir_vm=False, hot_threshold=4, loop_threshold=2
    ) as rt:
        for _ in range(6):
            assert sum_builtin(ints) == sum(ints)
            assert sum_loop_i(ints) == sum(ints)
            assert sum_loop_f(floats) == ref_sum_f
            assert dot_i(ints, ints) == sum(a * b for a, b in zip(ints, ints))
            assert dot_f(floats, floats) == ref_dot_f
            assert fused_affine_i(ints) == sum(x * 3 - 1 for x in ints if x > 0)
            assert first_neg([1, 2, -5, 4]) == 2
            assert first_neg([1, 2, 3, 4]) == -1
            assert count_pos(ints) == sum(1 for x in ints if x > 0)
            assert count_byte(data, 65) == data.count(65)
            assert count_byte(data, 999) == 0
            assert sum_plus_extra(ints) == sum(ints) + 1

        st = rt.stats()["tier3"]
        assert st["zig_compiled"] == 0
        has_pep709 = sys.version_info >= (3, 12)
        expected_fns = [sum_builtin, sum_loop_i, sum_loop_f, dot_i, dot_f, first_neg, count_pos, count_byte]
        if has_pep709:
            expected_fns.append(fused_affine_i)
        assert st["kernel_matches"] >= len(expected_fns)
        for fn in expected_fns:
            assert epona.hook.code_stats(fn.__code__)["hits"] >= 3, f"{fn.__name__} did not hit natively!"
        # Partial match MUST NOT attach
        assert epona.hook.code_stats(sum_plus_extra.__code__)["hits"] == 0

        # Edge-case fallback parity: overflow, early-exit before invalid tail, mixed types
        assert sum_loop_i([10**30, 1]) == 10**30 + 1
        assert first_neg([-1, "not_an_int"]) == 0
        with pytest.raises(TypeError):
            first_neg([1, "not_an_int"])


def test_literal_byte_count_uses_direct_simd_with_scalar_evolution():
    def count_bytes(data):
        total = 0
        for b in data:
            if b == 65:
                total += 1
        return total

    def count_reversed(data):
        total = 0
        for b in data:
            if 255 == b:
                total += 1
        return total

    def count_out_of_range(data):
        total = 0
        for b in data:
            if b == 1 << 40:
                total += 1
        return total

    def overwritten_needle(data, needle):
        needle = 65
        total = 0
        for b in data:
            if b == needle:
                total += 1
        return total

    class CustomBytes(bytes):
        def __iter__(self):
            return iter((65, 65, 65))

    data = bytes(range(256)) * 16
    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                       enable_scalar_evolution=True, hot_threshold=4, loop_threshold=2) as rt:
        for _ in range(8):
            assert count_bytes(data) == data.count(65)
            assert count_reversed(data) == data.count(255)
            assert count_out_of_range(data) == 0
            assert overwritten_needle(data, 0) == data.count(65)
        for fn in (count_bytes, count_reversed, count_out_of_range):
            record = next(r for r in rt.stats()["tier3"]["functions"] if r["qualname"].endswith(fn.__qualname__))
            assert "kernel:core.direct.count_byte_literal" in record["optimizations"]
            assert epona.hook.code_stats(fn.__code__)["hits"] >= 4
        assert not any(r["qualname"].endswith(overwritten_needle.__qualname__) and r["tier"] == "tier3-kernel"
                       for r in rt.stats()["tier3"]["functions"])
        for size in (0, 1, 15, 16, 31, 32, 33, 63, 64, 65, len(data)):
            assert count_bytes(data[:size]) == data[:size].count(65)
        mutable = bytearray(data)
        for _ in range(8):
            assert count_bytes(mutable) == mutable.count(65)
        mutable[:] = b"A" * 65
        assert count_bytes(mutable) == 65
        mutable.clear()
        assert count_bytes(mutable) == 0
        assert count_bytes(CustomBytes(b"")) == 3

