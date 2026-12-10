import gc
import subprocess
import sys

import pytest

import epona


pytestmark = pytest.mark.skipif(
    sys.version_info[:2] != (3, 12) or not epona.HOOK_AVAILABLE,
    reason="the PEP 709 region matcher is qualified on CPython 3.12",
)


def map_rows(fn, values):
    return [fn((i, values)) for i in range(len(list(values)))]


def coefficient(i, j):
    return 1.0 / (i + j + 1)


def weight_row(pair):
    i, values = pair
    total = 0.0
    for j, amount in enumerate(values):
        total += coefficient(i, j) * amount
    return total


def reverse_weight_row(pair):
    i, values = pair
    total = 0.0
    for j, amount in enumerate(values):
        total += coefficient(i, j) * amount * -1.0
    return total


def test_automatic_preparation_revalidates_and_reacquires_input():
    # Exercise the fast path before any test plugins can register GC callbacks.
    subprocess.run([sys.executable, __file__], check=True)


def check_automatic_preparation():
    values = [1.0, 2.0, 3.0] * 8
    expected = map_rows(weight_row, values)
    opposite = map_rows(reverse_weight_row, values)
    with epona.install(enable_prepared_sequences=True, enable_zig_jit=False,
                       enable_tier1=False, enable_tier2=False, hot_threshold=4) as runtime:
        for _ in range(5):
            assert map_rows(weight_row, values) == expected
            assert map_rows(reverse_weight_row, values) == opposite
        earlier, rows = epona.core.prepared_counts()
        assert earlier > 0 and rows >= len(values) * earlier
        values[0] = -15.0
        expected = [weight_row((i, values)) for i in range(len(values))]
        assert map_rows(weight_row, values) == expected
        assert epona.core.prepared_counts()[0] == earlier + 1
        assert any("vm:prepared-sequence" in f["optimizations"] for f in runtime.stats()["tier3"]["functions"])
        calls = []

        def impure(pair):
            calls.append(pair[0])
            return pair[1][0]

        assert map_rows(impure, values) == [values[0]] * len(values)
        assert calls == list(range(len(values)))
        old = coefficient.__code__
        def replacement(i, j):
            return 2.0
        coefficient.__code__ = replacement.__code__
        try:
            before = epona.core.prepared_counts()
            assert map_rows(weight_row, values) == [2.0 * sum(values)] * len(values)
            assert epona.core.prepared_counts() == before
        finally:
            coefficient.__code__ = old
        def gc_callback(phase, info):
            pass
        gc.callbacks.append(gc_callback)
        try:
            assert map_rows(weight_row, values) == expected
            assert epona.core.prepared_counts() == before
        finally:
            gc.callbacks.remove(gc_callback)


if __name__ == "__main__":
    check_automatic_preparation()
