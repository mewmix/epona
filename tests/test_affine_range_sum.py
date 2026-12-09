"""Differential and native-dispatch tests for exact affine range reductions."""

import builtins
import types

from hypothesis import given, settings, strategies as st
import pytest

import epona


def affine(start, stop, step, scale, bias, seed):
    total = seed
    for value in range(start, stop, step):
        total += bias + scale * value
    return total


def run_native(tmp_path):
    return epona.install(cache_dir=tmp_path, loop_threshold=1, enable_zig_jit=False,
                         enable_tier1=False, enable_tier2=False)


def code_hits(fn):
    return (epona.hook.code_stats(fn.__code__) or {}).get("hits", 0)


def test_affine_range_property(tmp_path):
    int64 = st.integers(-(1 << 63), (1 << 63) - 1)
    small_steps = st.integers(-127, 127).filter(bool)

    @settings(max_examples=300, deadline=None, derandomize=True)
    @given(start=int64, count=st.integers(1, 32), step=small_steps, scale=int64,
           bias=int64, seed=int64)
    def compare(start, count, step, scale, bias, seed):
        stop = min(max(start + step * count, -(1 << 63)), (1 << 63) - 1)
        args = start, stop, step, scale, bias, seed
        expected = affine(*args)
        with run_native(tmp_path):
            # A stable small call attaches the specialization before wide samples.
            assert affine(0, 2, 1, 1, 0, 0) == 1
            before = code_hits(affine)
            result = affine(*args)
            assert type(result) is int and result == expected
            if len(range(start, stop, step)) > 0:
                assert code_hits(affine) == before + 1

    compare()


def test_very_wide_iteration_spaces_and_results(tmp_path):
    low, high = -(1 << 63), (1 << 63) - 1
    small_cases = [
        (high, low, low, high, high, high),
        (low, high, high, low, low, low),
        (high - 7, high, 1, high, low, high),
        (low + 7, low, -1, high, low, low),
        (-3, 4, 1, high, 0, 1),  # Intermediate sums exceed i64 and cancel.
    ]
    expected = [affine(*args) for args in small_cases]
    with run_native(tmp_path) as runtime:
        for args, result in zip(small_cases, expected, strict=True):
            assert affine(*args) == result
        assert code_hits(affine) == len(small_cases)
        # Divide the full interval into its negative and nonnegative parts.
        positive_sum = (high - 1) * high // 2
        negative_sum = -(1 << 63) * ((1 << 63) + 1) // 2
        size = (1 << 64) - 1
        assert affine(low, high, 1, high, high, high) == (
            (positive_sum + negative_sum) * high + size * high + high
        )
        assert affine(high, low, -1, high, low, low) == (
            (positive_sum + negative_sum + high - low) * high + size * low + low
        )
        assert code_hits(affine) == len(small_cases) + 2
        assert runtime.stats()["tier3"]["zig_compiled"] == 0


def test_affine_deopt_and_empty_seed_identity(tmp_path):
    class Effector(int):
        def __mul__(self, other):
            calls.append(other)
            return 100

    calls = []
    seed = int("145197825158745591")
    with run_native(tmp_path):
        assert affine(0, 3, 1, 2, 1, seed) == seed + 9
        before = code_hits(affine)
        assert affine(0, 0, 1, 2, 1, seed) is seed
        with pytest.raises(ValueError, match=r"range\(\) arg 3 must not be zero"):
            affine(0, 0, 0, 2, 1, seed)
        assert affine(0, 2, 1, Effector(8), -5, 0) == 190
        assert calls == [0, 1]
        assert affine(0, 2, 1, 1 << 90, 0, 0) == 1 << 90
        assert affine(False, True, 1, 1, 0, 0) == 0
        assert code_hits(affine) == before
        assert epona.hook.get_stats()["value_deopts"] >= 3


def test_canonical_range_required_before_and_after_attachment(tmp_path, monkeypatch):
    original = builtins.range

    def replacement(*args):
        if args == (0, 99, 1):
            return original(0, 3, 1)
        return original(*args)

    args = (0, 99, 1, 1, 0, 0)
    with run_native(tmp_path):
        assert affine(*args) == 4851
        with monkeypatch.context() as patch:
            patch.setattr(builtins, "range", replacement)
            assert affine(*args) == 3
        assert code_hits(affine) == 1

    with monkeypatch.context() as patch:
        patch.setattr(builtins, "range", replacement)
        with run_native(tmp_path):
            assert affine(*args) == 3
            assert code_hits(affine) == 0

    no_builtins = types.FunctionType(affine.__code__, {"__builtins__": {}})
    custom_builtins = types.FunctionType(affine.__code__, {"__builtins__": {"range": replacement}})
    with run_native(tmp_path):
        with pytest.raises(NameError, match="name 'range' is not defined"):
            no_builtins(*args)
        assert custom_builtins(*args) == 3
        assert code_hits(custom_builtins) == 0


def test_partial_structures_keep_iteration_semantics(tmp_path):
    seen = []

    def observable(stop):
        total = 0
        for i in range(stop):
            seen.append(i)
            total += i
        return total

    def reads_final_index(stop):
        total = 0
        for i in range(stop):
            total += i
        return total + i

    with run_native(tmp_path):
        assert observable(5) == 10
        assert seen == [0, 1, 2, 3, 4]
        assert reads_final_index(5) == 14
        assert code_hits(observable) == code_hits(reads_final_index) == 0


def test_simple_range_direct_kernel_and_namespace_guard(tmp_path):
    namespace = {"scale": 7}
    exec(
        "def total(stop):\n"
        "    accum = 0\n"
        "    for index in range(stop):\n"
        "        accum += index\n"
        "    return accum\n"
        "def scaled(stop):\n"
        "    accum = 0\n"
        "    for index in range(stop):\n"
        "        accum += scale * index\n"
        "    return accum\n",
        namespace,
    )
    total, scaled = namespace["total"], namespace["scaled"]
    high = (1 << 63) - 1
    with run_native(tmp_path) as runtime:
        assert total(10) == 45
        assert code_hits(total) == 1
        assert total(high) == high * (high - 1) // 2
        assert total(-high) == 0
        assert total(0) == 0
        assert code_hits(total) == 4
        assert scaled(5) == 70
        assert code_hits(scaled) == 1
        namespace["scale"] = -10
        assert scaled(5) == -100
        counters = epona.hook.get_stats()
        assert counters["dep_invalidations"] > 0 or runtime.stats()["tier3"]["invalidations"] > 0
