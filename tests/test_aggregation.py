import gc
import operator
import random
import sys

import pytest

import epona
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


def grouped(rows, queries):
    out = []
    for query in queries:
        total = 0
        for key, value in rows:
            if key == query:
                total += value
        out.append(total)
    return out


def windows(bounds, rows):
    return [sum([value for key, value in rows if lo <= key < hi]) for lo, hi in bounds]


def counts(symbols, names):
    return [sum([1 for symbol in symbols if symbol == name]) for name in names]


def projections(factors, values):
    return [sum([x * factor for x in values]) for factor in factors]


def cross_sum(xs, ys):
    total = 0
    for x in xs:
        for y in ys:
            total += x + y
    return total


def hits(fn):
    return (hook.code_stats(fn.__code__) or {}).get("hits", 0)


@pytest.fixture
def isolated_gc():
    original = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = original


@pytest.mark.parametrize("fn,strategy", [(grouped, "hash"), (windows, "prefix"), (counts, "hash"),
                                         (projections, "factor"), (cross_sum, "factor")])
def test_automatic_regions(fn, strategy, isolated_gc):
    if sys.version_info < (3, 12) and fn in (windows, counts, projections):
        pytest.skip("requires PEP 709")
    rng = random.Random(42)
    cases = []
    for _ in range(10):
        xs = [rng.choice([-(1 << 63), (1 << 63) - 1, 0, 1, -1]) for _ in range(113)]
        ys = tuple(rng.randrange(-10, 11) for _ in range(97))
        if fn is grouped:
            args = (list(zip(ys, xs)), ys)
        elif fn is counts:
            args = (list(map(str, xs)), tuple(map(str, ys)))
        elif fn is windows:
            args = (list(zip(ys, reversed(ys))), list(zip(ys, xs)))
        else:
            args = (xs, ys)
        cases.append((args, fn(*args)))
    with epona.install(enable_zig_jit=False, enable_disk_cache=False, enable_scalar_evolution=True) as rt:
        for _ in range(4):
            fn(*args)
        report = rt.tier3.analyze_callable(fn, args)
        assert report["representation"] == strategy
        assert report["dispatch_mode"] == "precompiled:indexed-aggregation"
        gc.collect()
        before = hits(fn)
        for args, expected in cases:
            result = fn(*args)
            assert type(result) is type(expected) and result == expected
            if type(result) is list:
                assert all(type(x) is int for x in result)
        assert hits(fn) - before == len(cases)
        before = hits(fn)
        assert rt.tier3.analyze_callable(fn, ([], []))["dispatch_mode"] == "python"
        assert fn([], []) == (0 if fn is cross_sum else [])
        assert hits(fn) == before


def test_revalidate_before_callbacks_and_errors(isolated_gc):
    events = []

    class Key:
        def __eq__(self, other):
            events.append(other)
            return True

    rows = [[0, 2]] * 100
    queries = [0, 1] * 60
    with epona.install(enable_zig_jit=False, enable_disk_cache=False):
        for _ in range(6):
            assert grouped(rows, queries) == [200, 0] * 60
        gc.collect()
        rows[0] = (1, -5)
        queries[0] = 1
        before = hits(grouped)
        assert grouped(rows, queries)[:3] == [-5, -5, 198]
        assert hits(grouped) == before + 1
        before = hits(grouped)
        assert grouped([(0, 1)], [0]) == [1]
        assert grouped([], queries) == [0] * len(queries)
        assert grouped(rows, []) == []
        gc.callbacks.append(lambda *_: None)
        try:
            assert grouped(rows, queries)[0] == -5
        finally:
            gc.callbacks.pop()
        rows[-1] = (Key(), 2)
        assert grouped(rows, queries)[0] == -3
        assert events == queries
        rows[-1] = (1, 10**100)
        assert grouped(rows, queries)[0] == 10**100 - 5
        rows[-1] = (1, 0.5)
        assert grouped(rows, queries)[0] == -4.5
        rows[-1] = (1,)
        with pytest.raises(ValueError, match="not enough values"):
            grouped(rows, queries)
        assert hits(grouped) == before


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 709")
def test_sum_shadowing_and_near_misses(isolated_gc):
    from epona.tier3.aggregation import match_aggregate

    def shifted(xs, ys):
        return [sum([2 for x in xs if x == y]) for y in ys]

    def mutates(xs, ys):
        return [sum([xs.pop() for x in xs if x == y]) for y in ys]

    args = (["a"] * 100, ["a", "b"] * 50)
    for fn in (shifted, mutates):
        assert match_aggregate(fn.__code__, args, fn.__globals__, fn.__builtins__) is None
    with epona.install(enable_zig_jit=False, enable_disk_cache=False):
        for _ in range(6):
            assert counts(*args) == [100, 0] * 50
        assert hits(counts) > 0
        globals()["sum"] = lambda seq: 37
        try:
            assert counts(*args) == [37] * 100
        finally:
            del globals()["sum"]


def test_first_expensive_call_and_pre_dispatch_size_guard(isolated_gc, monkeypatch):
    import epona.tier3.aggregation as aggregation

    calls = []
    original = aggregation.collection_pending

    def checked():
        calls.append(1)
        return original()

    monkeypatch.setattr(aggregation, "collection_pending", checked)
    rows = [(0, 2)] * 1024
    queries = [0, 1] * 128
    with epona.install(enable_zig_jit=False, loop_threshold=20):
        for _ in range(25):
            assert grouped(rows[:2], queries[:2]) == [4, 0]
        assert not calls and hits(grouped) == 0
        gc.collect()
        assert grouped(rows, queries) == [2048, 0] * 128
        assert hits(grouped) == 1 and len(calls) == 1
        assert grouped(rows[:2], queries[:2]) == [4, 0]
        assert hits(grouped) == 1 and len(calls) == 1


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires PEP 709")
def test_first_call_prepared_set(isolated_gc):
    def overlap(rows, pairs):
        return [len(rows[i] & rows[j]) for i, j in pairs]

    rows = [set(range(i, i + 128)) for i in range(16)]
    pairs = [(0, 3), (1, 1)] * 1024
    with epona.install(enable_zig_jit=False, loop_threshold=20):
        gc.collect()
        assert overlap(rows, pairs) == [125, 128] * 1024
        assert hits(overlap) == 1
        assert overlap(rows, pairs[:1]) == [125]
        assert hits(overlap) == 1
