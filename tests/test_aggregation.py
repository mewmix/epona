import operator
import random
import sys

import pytest

from epona.native_loader import GUARD_FALLBACK, core, hook


pytestmark = pytest.mark.skipif(not hasattr(hook, "_aggregate_provider"),
                                reason="native aggregation adapter unavailable")


@pytest.mark.parametrize("seed", range(8))
def test_index_differential(seed):
    rng = random.Random(seed)
    limits = [-(1 << 63), -1, 0, 1, (1 << 63) - 1]
    keys = limits + list(range(-8, 9))
    rows = [(rng.choice(keys), rng.choice(limits)) for _ in range(131)]
    probes = tuple(rng.choice(keys + [12]) for _ in range(97))
    provider = hook._aggregate_provider()
    for op, predicate in enumerate((operator.eq, operator.lt, operator.le, operator.gt, operator.ge)):
        expected = [sum(v for k, v in rows if predicate(k, x)) for x in probes]
        assert core._aggregate_region(provider, rows, probes, op, 1) == expected
        counts = [sum(predicate(k, x) for k, v in rows) for x in probes]
        assert core._aggregate_region(provider, rows, probes, op, 3) == counts
    windows = list(zip(probes, reversed(probes)))
    assert core._aggregate_region(provider, rows, windows, 5, 1) == [
        sum(v for k, v in rows if lo <= k < hi) for lo, hi in windows]
    values = [v for k, v in rows]
    for op, expression in enumerate((operator.mul, operator.add), 6):
        expected = [sum(expression(v, x) for v in values) for x in probes]
        assert core._aggregate_region(provider, values, probes, op, 0) == expected
        assert core._aggregate_region(provider, values, probes, op, 4) == sum(expected)


def test_snapshot_guards_and_lifetimes():
    class Key(str):
        def __hash__(self):
            pytest.fail("called a key protocol")

    class Rows(list):
        def __len__(self):
            pytest.fail("called a container protocol")

    provider = hook._aggregate_provider()

    def count(rows, queries):
        return core._aggregate_region(provider, rows, queries, 0, 2)

    key = "a dynamic key".split()[1]
    rows = [key] * 128
    probes = ["".join(["dynam", "ic"]), "\ud800"] * 64
    refs = sys.getrefcount(key)
    assert count(rows, probes) == [128, 0] * 64
    assert sys.getrefcount(key) == refs
    assert count([b"x"] * 128, (b"x", b"z") * 64) == [128, 0] * 64
    assert count(Rows(rows), probes) is GUARD_FALLBACK
    for invalid in (True, Key(key), 1.0, 2**64, b"dynamic"):
        assert count(rows + [invalid], probes) is GUARD_FALLBACK
    assert count([1 << 80] * 128, [1] * 128) is GUARD_FALLBACK
    assert count(rows, []) is GUARD_FALLBACK
    assert count([key], [key]) is GUARD_FALLBACK
    assert count(rows, probes * 2048) is GUARD_FALLBACK
