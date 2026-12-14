"""Comprehensive correctness, edge-case, guard, and Tier 3 recognition tests for exact convolution."""

from __future__ import annotations

import random

import pytest

import epona
from epona.native_loader import GUARD_FALLBACK, core


def _ref_linear(a, b):
    if not a or not b:
        return []
    out = [0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            out[i + j] += x * y
    return out


def _ref_correlate(a, b):
    nb = len(b)
    out = [0] * (len(a) + nb - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            out[i + nb - 1 - j] += x * y
    return out


def _ref_cyclic(a, b, mod):
    out = [0] * mod
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            out[(i + j) % mod] += x * y
    return out


def test_core_convolve_all_variants_and_algorithms():
    rng = random.Random(2026)
    a = [rng.randint(-5000, 5000) for _ in range(97)]
    b = [rng.randint(-5000, 5000) for _ in range(131)]
    expected = _ref_linear(a, b)

    # All 6 NTT variants
    for variant in range(6):
        got = core._convolve_exact(a, b, 0, -1, 4, variant, 0)
        assert got == expected, f"NTT variant {variant} mismatch"

    # All algorithms: auto(0), direct(1), karatsuba(2), kronecker(3), ntt(4), overlap_add(5)
    for algo in range(6):
        got = core._convolve_exact(a, b, 0, -1, algo, 5, 0)
        assert got == expected, f"algo {algo} mismatch"


def test_core_convolve_multiprime_crt_and_extremes():
    # Signed extreme i64 values force 5-6 prime CRT + i256 boxing!
    i64_max = (1 << 63) - 1
    i64_min = -(1 << 63)
    a = [i64_max if i % 2 == 0 else i64_min for i in range(73)]
    b = [i64_min if i % 3 == 0 else i64_max - i for i in range(65)]
    expected = _ref_linear(a, b)

    for algo in (0, 1, 4, 5):
        got = core._convolve_exact(a, b, 0, -1, algo, 5, 0)
        assert got == expected, f"extreme i64 mismatch for algo={algo}"
        assert all(type(v) is int for v in got)

    # Truncated and zero-padded output lengths
    assert core._convolve_exact(a, b, 0, 40, 4, 5, 0) == expected[:40]
    assert core._convolve_exact(a, b, 0, 200, 4, 5, 0) == expected + [0] * (200 - len(expected))

    # Cross-correlation and cyclic wrap-around
    assert core._convolve_exact(a, b, 1, -1, 4, 5, 0) == _ref_correlate(a, b)
    assert core._convolve_exact(a, b, 2, 32, 4, 5, 0) == _ref_cyclic(a, b, 32)


def test_core_convolve_fallback_contracts():
    class MyInt(int):
        pass

    assert core._convolve_exact([True, False], [1, 2]) is GUARD_FALLBACK
    assert core._convolve_exact([1.0, 2.0], [1, 2]) is GUARD_FALLBACK
    assert core._convolve_exact([MyInt(1), 2], [3, 4]) is GUARD_FALLBACK
    assert core._convolve_exact([1 << 70, 1], [1, 2]) is GUARD_FALLBACK
    assert core._convolve_exact([1, 2], [3, 4], 0, 0) is GUARD_FALLBACK
    assert core._convolve_exact([], [1, 2]) is GUARD_FALLBACK
    assert core._convolve_exact([], [1, 2], 0, -1, 0, 5, 2) == []


def test_tier3_transparent_convolution_and_correlation_hits():
    def poly_mul_range(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i in range(len(a)):
            for j in range(len(b)):
                out[i + j] += a[i] * b[j]
        return out

    def poly_mul_enum_sparse(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i, x in enumerate(a):
            if x:
                for j, y in enumerate(b):
                    out[i + j] += x * y
        return out

    def correlate_full(a, b):
        nb = len(b)
        out = [0] * (len(a) + nb - 1)
        for i in range(len(a)):
            for j in range(nb):
                out[i + nb - 1 - j] += a[i] * b[j]
        return out

    def poly_mul_trunc(a, b, limit):
        out = [0] * limit
        for i in range(min(len(a), limit)):
            for j in range(min(len(b), limit - i)):
                out[i + j] += a[i] * b[j]
        return out

    def convolve_cyclic(a, b, mod):
        out = [0] * mod
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                out[(i + j) % mod] += x * y
        return out

    rng = random.Random(7)
    a = [rng.randint(-1000, 1000) for _ in range(128)]
    b = [rng.randint(-1000, 1000) for _ in range(140)]

    exp_lin = _ref_linear(a, b)
    exp_cor = _ref_correlate(a, b)
    exp_cyc = _ref_cyclic(a, b, 64)

    with epona.install(enable_zig_jit=False) as rt:
        # Call-1 immediate admission because 128 * 140 >= 8192!
        assert poly_mul_range(a, b) == exp_lin
        assert poly_mul_enum_sparse(a, b) == exp_lin
        assert correlate_full(a, b) == exp_cor
        assert poly_mul_trunc(a, b, 50) == exp_lin[:50]
        assert convolve_cyclic(a, b, 64) == exp_cyc

        # Fallback on floats & bigints preserves exact Python behavior without errors
        assert poly_mul_range([1.5, 2.0], [2.0, 4.0]) == [3.0, 10.0, 8.0]
        big = 1 << 80
        assert poly_mul_range([big, 1], [big, -1]) == [big * big, 0, -1]

        st = rt.stats()["tier3"]
        assert st["native_hits"] >= 5, f"expected >=5 native hits, got {st}"


def test_tier3_unchanged_upstream_sympy_convolution_int():
    sympy_conv = pytest.importorskip("sympy.discrete.convolutions")
    convolution_int = sympy_conv.convolution_int

    rng = random.Random(1234)
    a = [rng.randint(-10000, 10000) for _ in range(256)]
    b = [rng.randint(-10000, 10000) for _ in range(192)]
    expected = convolution_int(a, b)
    zeros_a = [0] * 32
    zeros_b = [0] * 32
    trail_a = [1, 2, 3, 0, 0] + [0] * 20
    trail_b = [4, 5, 0, 0] + [0] * 20

    with epona.install(enable_zig_jit=False) as rt:
        got = convolution_int(a, b)
        assert got == expected
        # All-zero product returns [0] (matching SymPy)
        assert convolution_int(zeros_a, zeros_b) == [0]
        # Trailing zeros stripped (matching SymPy)
        assert convolution_int(trail_a, trail_b) == [4, 13, 22, 15]
        # Empty input still raises ValueError via conservative fallback
        with pytest.raises(ValueError):
            convolution_int([], [1, 2])
        # Wide >i64 input falls back cleanly to SymPy
        big = 1 << 80
        assert convolution_int([big] * 20, [big] * 20) == _ref_linear([big] * 20, [big] * 20)

        st = rt.stats()["tier3"]
        assert st["native_hits"] >= 3, f"expected >=3 SymPy convolution_int hits, got {st}"


@pytest.mark.parametrize("shape", ["zero", "sparse", "skew", "cancel"])
def test_exact_auto_and_forced_paths(shape):
    a = [1, -1] * 48 + [1]
    b = [2] * 151
    if shape == "zero":
        a = [0] * 65
    elif shape == "sparse":
        a = [0] * 510 + [1, -3]
        b = [-2] + [0] * 1023
    elif shape == "skew":
        a, b = a * 5, b * 19
    for mode, limit, expected in (
        (0, -1, _ref_linear(a, b)),
        (1, -1, _ref_correlate(a, b)),
        (2, 37, _ref_cyclic(a, b, 37)),
        (0, 29, _ref_linear(a, b)[:29]),
    ):
        for algo in range(6):
            assert core._convolve_exact(a, b, mode, limit, algo, 5, 0) == expected, (shape, mode, algo)


@pytest.mark.skipif(__import__("sys").version_info[:2] != (3, 12), reason="3.12 loop edges")
def test_normalize_renamed_products_indices_and_stores(monkeypatch):
    from epona.tier3.convolution import _normalized_linear

    def products(left, right):
        result = [0] * (len(left) + len(right) - 1)
        for m, u in enumerate(left):
            for n, v in enumerate(right):
                k = n + m
                z = v * u
                result[k] += z
        return result

    def expanded(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                out[j+i] = y*x + out[i+j]
        return out

    def wrong(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                out[j+i] = y*x + out[i+i]
        return out

    assert not _normalized_linear(wrong.__code__)
    a, b = list(range(-100, 127)), list(range(100))
    expected = _ref_linear(a, b)
    with epona.install(enable_normalized_convolution=True, enable_zig_jit=False):
        for func in (products, expanded):
            assert _normalized_linear(func.__code__)
            for _ in range(4):
                assert func(a, b) == expected
            assert epona.hook.code_stats(func.__code__)["hits"]
            assert func([0.5], [4]) == [2.0]
        monkeypatch.setitem(products.__globals__, "enumerate", lambda _: ())
        assert products(a, b) == [0] * (len(a) + len(b) - 1)
