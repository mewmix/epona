"""Exact integer and guard checks for compiler-free Euclidean floor sums."""

from hypothesis import given, settings, strategies as st
import pytest

import epona


def floor_sum(start, stop, step, slope, intercept, divisor, seed):
    total = seed
    for i in range(start, stop, step):
        total += (slope * i + intercept) // divisor
    return total


def install(tmp_path):
    return epona.install(cache_dir=tmp_path, loop_threshold=1, enable_zig_jit=False,
                         enable_tier1=False, enable_tier2=False)


def hits():
    return (epona.hook.code_stats(floor_sum.__code__) or {}).get("hits", 0)


def test_floor_sum_signed_differential(tmp_path):
    @settings(max_examples=350, derandomize=True, deadline=None)
    @given(
        start=st.integers(-(1 << 32), (1 << 32) - 1),
        count=st.integers(1, 50),
        step=st.integers(-128, 128).filter(bool),
        slope=st.integers(-100_000, 100_000),
        intercept=st.integers(-(1 << 48), (1 << 48) - 1),
        divisor=st.integers(-((1 << 32) - 1), (1 << 32) - 1).filter(bool),
        seed=st.integers(-(1 << 63), (1 << 63) - 1),
    )
    def compare(start, count, step, slope, intercept, divisor, seed):
        args = start, start + step * count, step, slope, intercept, divisor, seed
        expected = floor_sum(*args)
        with install(tmp_path) as runtime:
            actual = floor_sum(*args)
            assert type(actual) is int and actual == expected
            assert hits() == 1
            assert runtime.stats()["tier3"]["zig_compiled"] == 0

    compare()


def test_floor_sum_long_ranges_and_big_results(tmp_path):
    with install(tmp_path):
        assert floor_sum(0, 3, 1, 3, 1, -2, 0) == -7
        assert hits() == 1
        assert floor_sum(0, (1 << 32) - 1, 1, 0, -17, 5, 11) == 11 - 4 * ((1 << 32) - 1)
        assert hits() == 2
        m = 4_294_967_291
        # Residues of 5*k + 9 permute 0..m-1, because m is coprime to 5.
        n = m
        summed_numerators = 5 * n * (n - 1) // 2 + 9 * n
        assert floor_sum(0, n, 1, 5, 9, m, 0) == (summed_numerators - n * (n - 1) // 2) // m
        assert hits() == 3
        a, b, n = -(1 << 63), (1 << 63) - 1, 113
        assert floor_sum(0, n, 1, a, b, 1, 7) == a * n * (n - 1) // 2 + b * n + 7
        assert hits() == 4
        # Verify the widened guard with a short traversal before exercising
        # cardinalities that cannot be enumerated during the test.
        assert floor_sum(0, 4, 1, b, 0, a, 0) == -6
        assert hits() == 5
        assert floor_sum(0, b, 1, b, 0, a, 0) == -b * (b - 1) // 2
        assert floor_sum(a, b, 1, 1, 0, 1, 0) == -((1 << 64) - 1)
        assert hits() == 7


def test_floor_sum_fallback_and_error_order(tmp_path):
    seed = int("4321987439219874321")

    class Divisor(int):
        def __rfloordiv__(self, lhs):
            calls.append(lhs)
            return 17

    calls = []
    with pytest.raises(ValueError) as stock_step_error:
        floor_sum(0, 0, 0, 2, 1, 0, seed)
    with pytest.raises(ZeroDivisionError) as stock_division_error:
        floor_sum(0, 1, 1, 2, 1, 0, seed)
    with install(tmp_path):
        assert floor_sum(0, 4, 1, 2, 1, 3, 0) == 4
        assert hits() == 1
        assert floor_sum(0, 0, 1, 2, 1, 0, seed) is seed
        assert floor_sum(0, 0, 1, 2, 1, Divisor(2), seed) is seed
        assert calls == []
        with pytest.raises(ValueError) as native_step_error:
            floor_sum(0, 0, 0, 2, 1, 0, seed)
        with pytest.raises(ZeroDivisionError) as native_division_error:
            floor_sum(0, 1, 1, 2, 1, 0, seed)
        assert native_step_error.value.args == stock_step_error.value.args
        assert native_division_error.value.args == stock_division_error.value.args
        assert floor_sum(0, 3, 1, 2, 1, Divisor(2), 0) == 51
        assert calls == [1, 3, 5]
        assert floor_sum(0, 3, 1, 1 << 62, 0, 1 << 32, 0) == 3 << 30
        assert floor_sum(2, 5, 1, 1 << 62, 0, 2, 0) == 9 << 61
        assert hits() == 3
        assert floor_sum(0, 3, 1, 1, 1, 1 << 16384, 0) == 0
        assert hits() == 3
