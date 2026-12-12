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
    import epona.tier3.reductions as reductions

    calls = []
    original = reductions.collection_pending

    def checked():
        calls.append(1)
        return original()

    monkeypatch.setattr(reductions, "collection_pending", checked)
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


def generated_totals(rows, queries):
    return [sum(value for key, value in rows if key == query) for query in queries]


def reversed_counts(queries, rows):
    return [sum(1 for key in rows if query >= key) for query in queries]


def generated_windows(rows, queries):
    return [sum(v for k, v in rows if start <= k < stop) for start, stop in queries]


def assigned_totals(rows, queries):
    out = []
    for query in queries:
        total = 0
        for key, value in rows:
            if query == key:
                total = total + value
        out.append(total)
    return out


def appended_projection(rows, queries):
    out = []
    for q in queries:
        out.append(sum(q * x for x in rows))
    return out


@pytest.mark.skipif(sys.version_info < (3, 12), reason="generator region requires vectorcall")
def test_generator_equivalents_on_first_call(isolated_gc):
    rng = random.Random(87)
    keys = [rng.randint(-10, 10) for _ in range(183)]
    values = [rng.choice([-(1 << 63), (1 << 63) - 1, 4, -3]) for _ in keys]
    rows = list(zip(keys, values))
    queries = [rng.randint(-12, 12) for _ in range(129)]
    cases = [(generated_totals, (rows, queries)), (assigned_totals, (rows, queries)),
             (generated_windows, (rows, list(zip(queries, queries[::-1])))),
             (reversed_counts, (queries, keys)), (appended_projection, (values, queries))]
    expected = [fn(*args) for fn, args in cases]
    with epona.install(enable_zig_jit=False, loop_threshold=20) as runtime:
        for (fn, args), reference in zip(cases, expected):
            gc.collect()
            assert fn(*args) == reference
            assert hits(fn) == 1
            assert runtime.tier3.analyze_callable(fn, args)["dispatch_mode"] == "precompiled:indexed-aggregation"
        rows[-1] = (queries[0], 10**90)
        assert generated_totals(rows, queries)[0] == sum(v for k, v in rows if k == queries[0])
        assert hits(generated_totals) == 1


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires sys.monitoring")
def test_generator_monitoring_and_shadowing(isolated_gc):
    import types

    monitoring = sys.monitoring
    child = next(c for c in generated_totals.__code__.co_consts if type(c) is types.CodeType)
    tool = next(i for i in range(6) if monitoring.get_tool(i) is None)
    events = []
    args = ([(1, 1)] * 100, [1] * 100)
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert generated_totals(*args) == [100] * 100
        assert hits(generated_totals) == 1
        monitoring.use_tool_id(tool, "aggregate test")
        try:
            monitoring.register_callback(tool, monitoring.events.PY_START, lambda *a: events.append(1))
            monitoring.set_local_events(tool, child, monitoring.events.PY_START)
            assert generated_totals(*args) == [100] * 100
            assert events and hits(generated_totals) == 1
        finally:
            monitoring.set_local_events(tool, child, 0)
            monitoring.register_callback(tool, monitoring.events.PY_START, None)
            monitoring.free_tool_id(tool)
        globals()["sum"] = lambda values: next(values)
        try:
            assert generated_totals(*args) == [1] * 100
        finally:
            del globals()["sum"]


def polynomial(n):
    total = 7
    for i in range(n):
        total += (2 * i + 1) ** 3 - i**2
    return total


def generator_poly(start, stop, step, a):
    return sum(a * i * i + 3 * i - 9 for i in range(start, stop, step))


def list_affine(start, stop, step, a):
    return sum([a * i + 2 for i in range(start, stop, step)])


def generator_affine(start, stop, step, scale, bias):
    return sum(scale * i + bias for i in range(start, stop, step))


def generator_floor(n, a, b):
    return sum((a * i + 3) // b for i in range(n))


def bare_range(n):
    return sum(range(n))


@pytest.mark.skipif(sys.version_info < (3, 12), reason="generator region requires vectorcall")
def test_first_call_closed_forms_and_differential(isolated_gc):
    def constant():
        return sum(i**2 for i in range(20000))

    cases = [(polynomial, (10000,)), (generator_poly, (20000, -2, -3, 7)),
             (list_affine, (0, 20000, 2, -3)), (generator_floor, (12000, 5, 11)),
             (generator_affine, (150000, -150000, -3, 7, -19)),
             (bare_range, (20000,)), (constant, ())]
    expected = [fn(*args) for fn, args in cases]
    rng = random.Random(35)
    inputs = [(rng.randint(-30, 30), rng.randint(-30, 30), rng.choice([-5, -1, 1, 3]),
               rng.choice([-(1 << 63), -1, 2, (1 << 63) - 1, 1 << 100])) for _ in range(100)]
    refs = [(generator_poly(*args), list_affine(*args)) for args in inputs]
    with epona.install(enable_zig_jit=False, enable_scalar_evolution=True, loop_threshold=50) as runtime:
        for (fn, args), reference in zip(cases, expected):
            gc.collect()
            assert fn(*args) == reference
            assert hits(fn) == 1, fn
        for args, reference in zip(inputs, refs):
            assert (generator_poly(*args), list_affine(*args)) == reference
        assert hits(generator_poly) > 50 and hits(list_affine) > 20
        with pytest.raises(ValueError, match="range"):
            generator_poly(1, 20, 0, 4)
        with pytest.raises(ZeroDivisionError):
            generator_floor(10, 2, 0)
        assert generator_floor(0, 2, 0) == 0
        assert runtime.tier3.analyze_callable(generator_floor, (12000, 5, 11))["dispatch_mode"].endswith(
            "affine_floor_sum")
        globals()["range"] = lambda *a: (3, 4)
        try:
            assert generator_poly(0, 100, 1, 1) == 28
        finally:
            del globals()["range"]


def test_decline_generator_effects_and_non_polynomials(isolated_gc):
    def calls(rows, queries):
        return [sum(visit(x) for x in rows if x == q) for q in queries]

    def visit(x):
        seen.append(x)
        return 3

    def filtered(n):
        return sum(i * i for i in range(n) if i % 2)

    def fourth(n):
        return sum(i**4 for i in range(n))

    def floating(n):
        return sum(i + 0.5 for i in range(n))

    seen = []
    cases = [(filtered, (10000,)), (fourth, (10000,)), (floating, (10000,))]
    expected = [fn(*args) for fn, args in cases]
    with epona.install(enable_zig_jit=False):
        for (fn, args), reference in zip(cases, expected):
            assert fn(*args) == reference and hits(fn) == 0
        assert calls([1] * 100, [1] * 100) == [300] * 100
        assert len(seen) == 10000 and hits(calls) == 0
