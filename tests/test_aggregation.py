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


def squared_distances(values, centers):
    return [sum((v - c) ** 2 for v in values) for c in centers]


def expanded_distances(values, centers):
    return [sum([v * v - 2 * v * c + c * c for v in values]) for c in centers]


def distances_loop(centers, values):
    results = []
    for c in centers:
        total = 0
        for v in values:
            total = total + (c - v) * (c - v)
        results.append(total)
    return results


def quadratic_total(xs, ys):
    total = 0
    for x in xs:
        for y in ys:
            total += (x + 2 * y - 3) * (x - y + 7)
    return total


def cancelled(xs, ys):
    total = 0
    for x in xs:
        for y in ys:
            total += (x + 1) * y - y
    return total


@pytest.mark.parametrize("fn", [squared_distances, expanded_distances, distances_loop, quadratic_total, cancelled])
def test_moment_admission(fn, isolated_gc):
    if sys.version_info < (3, 12) and fn in (squared_distances, expanded_distances):
        pytest.skip("needs inlined comprehension")
    rng = random.Random(31)
    cases = []
    for _ in range(6):
        xs = [rng.randrange(-(1 << 63), 1 << 63) for _ in range(109)]
        ys = tuple(rng.choice([-(1 << 63), (1 << 63) - 1, 0, 1]) for _ in range(101))
        cases.append((xs, ys, fn(xs, ys)))
    with epona.install(enable_zig_jit=False, enable_disk_cache=False) as runtime:
        gc.collect()
        for xs, ys, expected in cases:
            before = hits(fn)
            result = fn(xs, ys)
            assert type(result) is type(expected) and result == expected
            if sys.version_info >= (3, 12):
                assert hits(fn) == before + 1
        report = runtime.tier3.analyze_callable(fn, (xs, ys))
        if fn is cancelled:
            assert report["representation"] == "factor" and report["expression"] == "*"
        else:
            assert report["representation"] == "moments"
            if fn is not quadratic_total:
                assert report["coefficients"] == (0, 0, 0, 1, -2, 1)
        before = hits(fn)
        assert fn([], []) == (0 if fn in (quadratic_total, cancelled) else [])
        assert hits(fn) == before


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_moment_mutation_and_fallback(isolated_gc):
    events = []

    class Custom(int):
        def __sub__(self, other):
            events.append(other)
            return int(self) - other

    rows = [1] * 109
    probes = list(range(101))
    reference = squared_distances(rows, probes)
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert squared_distances(rows, probes) == reference
        rows[0] = 3
        probes[0] = 4
        assert squared_distances(rows, probes)[0] == 108 * 9 + 1
        assert hits(squared_distances) == 2
        for v in (True, 1.5, 1 << 100, Custom(7)):
            rows[-1] = v
            result = squared_distances(rows, probes)
            plain = int(v) if type(v) is Custom else v
            expected = (3 - 4)**2 + 107 * (1 - 4)**2 + (plain - 4)**2
            assert result[0] == expected and type(result[0]) is type(expected)
        assert events == probes
        rows[-1] = None
        with pytest.raises(TypeError):
            squared_distances(rows, probes)
        assert squared_distances([], probes) == [0] * len(probes)
        assert squared_distances(rows, []) == []
        assert hits(squared_distances) == 2


def test_quadratic_rejections_and_bridge():
    from epona.tier3.aggregation import match_aggregate

    def cubic(xs, ys):
        return [sum((x-y)**3 for x in xs) for y in ys]

    def divide(xs, ys):
        return [sum(x // y for x in xs) for y in ys]

    def callback(xs, ys):
        return [sum(round(x-y) for x in xs) for y in ys]

    def coefficient_overflow(xs, ys):
        return [sum((x * (1 << 62)) * 4 + y for x in xs) for y in ys]

    def wrong_slot(xs, ys):
        total = 0
        for x in xs:
            for y in ys:
                total += (total - y) ** 2
        return total

    args = ([-(1 << 63)] * 100, [-(1 << 63)] * 100)
    for fn in (cubic, divide, callback, coefficient_overflow, wrong_slot):
        assert match_aggregate(fn.__code__, args, fn.__globals__, fn.__builtins__) is None

    provider = hook._aggregate_provider()
    for bad in (None, (1,), (1 << 90,) * 6, (True,) * 6):
        assert core._aggregate_region(provider, *args, 8, 0, bad) is GUARD_FALLBACK
    limit = -(1 << 63)
    expected = (1 + 2 * limit + 3 * limit**2) * limit * 10000
    assert core._aggregate_region(provider, *args, 8, 4, (limit,) * 6) == expected


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_randomized_quadratic_identities(isolated_gc):
    """Generate independent Python bytecode for products and squares of affine forms."""
    rng = random.Random(679)
    values = [rng.randrange(-(1 << 63), 1 << 63) for _ in range(100)]
    queries = tuple(rng.randrange(-(1 << 63), 1 << 63) for _ in range(96))

    def linear():
        a, b, c = (rng.randint(-20, 20) for _ in range(3))
        return f"({a} * v + {b} * q + {c})"

    cases = []
    for i in range(64):
        a, b = linear(), linear()
        term = (f"{a} ** 2", f"-{a} * {b}", f"{a} * {b}", f"{a} - {b}")[i % 4]
        namespace = {}
        exec(f"def case(values, queries):\n    return [sum({term} for v in values) for q in queries]",
             namespace)
        fn = namespace["case"]
        cases.append((term, fn, fn(values, queries)))

    with epona.install(enable_zig_jit=False, enable_disk_cache=False):
        for term, fn, expected in cases:
            gc.collect()
            assert fn(values, queries) == expected, term
            assert hits(fn) == 1, term


def check_batch(fn, args):
    expected = fn(*args)
    with epona.install(enable_zig_jit=False, enable_disk_cache=False):
        gc.collect()
        actual = fn(*args)
        assert type(actual) is type(expected) and actual == expected
        assert hits(fn) == 1


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
@pytest.mark.parametrize("term", [
    "abs(v-q)", "abs(2*q-2*v+3)", "max(v-q, 0)**2", "min(v,q)",
    "min(max(v-q,-3), 7)", "v*v if v <= q else q", "q if q > v else v*q",
    "v**2 for v in rows if v < q", "max(q-v,0)+max(v-q,0)",
])
def test_partition(term, isolated_gc):
    ns = {}
    gen = term if " for " in term else term + " for v in rows"
    exec(f"def case(rows, queries): return [sum({gen}) for q in queries]", ns)
    rows = [-(1 << 63), (1 << 63)-1, -5, -1, 0, 0, 1, 7, 8] * 16
    check_batch(ns["case"], (rows, tuple(reversed(rows))))


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_nested_builtin_invalidation(isolated_gc):
    ns = {}
    exec("def case(xs, ys): return [sum(abs(x-y) for x in xs) for y in ys]", ns)
    fn = ns["case"]
    xs = [3] * 100
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert fn(xs, xs) == [0] * 100
        assert hits(fn) == 1
        ns["abs"] = lambda x: 17
        assert fn(xs, xs) == [1700] * 100
        assert hits(fn) <= 1


def weighted(values, weights, centers):
    return [sum(w * (v - q)**2 for v, w in zip(values, weights)) for q in centers]


def weighted_abs(rows, centers):
    return [sum(w * abs(v - q) for v, w in rows) for q in centers]


def vector(rows, centers):
    return [sum((x-a)**2 + (y-b)**2 for x, y in rows) for a, b in centers]


def bilinear(rows, centers):
    return [sum(x*a + y*b for x, y in rows) for a, b in centers]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
@pytest.mark.parametrize("fn", [weighted, weighted_abs, vector, bilinear])
def test_weighted_and_vector(fn, isolated_gc):
    values = [-(1 << 63), (1 << 63)-1, -6, 0, 0, 5] * 24
    weights = tuple(reversed(values[2:]))
    pairs = list(zip(values, weights))
    if fn is weighted:
        args = (values + [None], weights, values)
    else:
        args = (pairs, values if fn is weighted_abs else pairs[::-1])
    check_batch(fn, args)


def pair_distance(xs):
    total = 0
    for i in range(len(xs)):
        for j in range(i+1, len(xs)):
            total += abs(xs[j] - xs[i])
    return total


def inversions(xs):
    total = 0
    for i in range(len(xs)):
        for j in range(i+1, len(xs)):
            if xs[i] > xs[j]:
                total += 1
    return total


def overlaps(rows, windows):
    return [sum(1 for a, b in rows if a <= hi and lo <= b) for lo, hi in windows]


@pytest.mark.parametrize("fn", [pair_distance, inversions, overlaps])
def test_order(fn, isolated_gc):
    if sys.version_info < (3, 12) and fn is overlaps:
        pytest.skip("requires generator admission")
    xs = [-(1 << 63), (1 << 63)-1, -6, 0, 0, 5] * 32
    windows = [(-8, -6), (-6, 0), (0, 0), (1, 6)] * 48
    check_batch(fn, (windows, windows[::-1]) if fn is overlaps else (xs,))


def weighted_overlap(rows, windows):
    return [sum(w for a, b, w in rows if a <= hi and lo <= b) for lo, hi in windows]


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_overlap_fallback(isolated_gc):
    rows = [(1, 1, 2), (1, 4, -5), (0, 2, 1 << 62)] * 50
    windows = [(1, 1), (0, 4), (3, 3)] * 40
    expected = weighted_overlap(rows, windows)
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert weighted_overlap(rows, windows) == expected
        assert hits(weighted_overlap) == 1
        rows[0] = (3, 1, 4)
        assert weighted_overlap(rows, windows)[1] == expected[1] + 2
        assert hits(weighted_overlap) == 1


def grouped_square(rows, queries):
    return [sum((v-q)**2 for k, v in rows if k == target) for target, q in queries]


def semi(rows, queries):
    return sum(1 for q in queries if q in rows)


def anti(rows, queries):
    return sum(1 for q in queries if q not in rows)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
@pytest.mark.parametrize("fn", [grouped_square, semi, anti])
@pytest.mark.parametrize("convert", [int, str, lambda x: bytes([x])])
def test_joins(fn, convert, isolated_gc):
    rows = [convert(i % 301) if convert in (int, str) else convert(i % 210) for i in range(400)]
    probes = rows[::-1] + [convert(251)] * 60
    if fn is grouped_square:
        rows = list(zip(rows, [-(1 << 63), 0] * 200))
        probes = list(zip(probes, [(1 << 63)-1, -7] * 230))
    check_batch(fn, (rows, probes))


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_derive_statistics():
    from epona.tier3.aggregation import match_aggregate
    for fn, required in [(weighted_abs, (0, 1)), (bilinear, (1,)), (grouped_square, (0, 1, 2))]:
        plan = match_aggregate(fn.__code__, ([], []), fn.__globals__, fn.__builtins__)
        assert plan.moments.required_orders == required
        assert plan.moments.grouped == (fn is grouped_square)
        assert plan.moments.weighted == (fn is weighted_abs)


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_algebraic_callback_and_trace_boundaries(isolated_gc):
    events = []

    class Value(int):
        def __sub__(self, q):
            events.append(q)
            return int(self)-q

    def distance(xs, qs):
        return [sum(abs(x-q) for x in xs) for q in qs]

    xs, qs = [3]*160, list(range(144))
    expected = distance(xs, qs)
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert distance(xs, qs) == expected
        assert hits(distance) == 1
        xs[-1] = Value(3)
        assert distance(xs, qs) == expected and events == qs
        xs[-1] = 1 << 90
        assert distance(xs, qs)[0] == (1 << 90)+159*3
        xs[-1] = 3.0
        assert type(distance(xs, qs)[0]) is float
        xs[-1] = None
        assert distance(xs, []) == [] and distance([], qs) == [0]*len(qs)
        with pytest.raises(TypeError):
            distance(xs, qs)
        xs[-1] = 3
        seen = []

        def trace(frame, event, arg):
            if frame.f_code is distance.__code__ and event == "call":
                seen.append(event)
            return None

        previous = sys.gettrace()
        try:
            sys.settrace(trace)
            assert distance(xs, qs) == expected
        finally:
            sys.settrace(previous)
        assert seen == ["call"] and hits(distance) == 1


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_weighted_shadow_and_mutation(isolated_gc):
    values, weights, queries = [2]*160, [4]*160, [1]*140
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert weighted(values, weights, queries) == [640]*140
        weights[-1] = -3
        assert weighted(values, weights, queries) == [633]*140
        assert hits(weighted) == 2
        weights[-1] = None
        with pytest.raises(TypeError):
            weighted(values, weights, queries)
        globals()["zip"] = lambda a, b: [(7, 9)]
        try:
            assert weighted(values, weights, queries) == [324]*140
        finally:
            del globals()["zip"]


def test_moment_bridge_envelope():
    provider = hook._aggregate_provider()
    limit = -(1 << 63)
    x = [limit]*128
    pairs = [(limit, limit)]*128
    for c in (1 << 22, -(1 << 22)):
        expected = (1+2*limit+3*limit**2)*c*limit*128
        assert core._aggregate_region(provider, pairs, x, 8, 1, (c,)*6) == [expected]*128
    for c in (-4194305, 4194305):
        assert core._aggregate_region(provider, pairs, x, 8, 1, (c,)*6) is GUARD_FALLBACK
    for op, flags, coeff in [(9, 0, (1,)*19), (10, 0, (1,)*12), (14, 0, (1,)*6),
                             (8, 8, (1,)*6), (9, 0, (False,)*20)]:
        assert core._aggregate_region(provider, x, x, op, flags, coeff) is GUARD_FALLBACK


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires generator admission")
def test_random_partition_identities(isolated_gc):
    rng = random.Random(101)
    rows = [rng.randrange(-100,100) for _ in range(160)]
    qs = [rng.randrange(-100,100) for _ in range(133)]
    cases = []
    for _ in range(32):
        a, b, c = (rng.randrange(-8,9) for _ in range(3))
        p = f"({a}*(v-q)+{b})"
        term = rng.choice((f"abs({p})", f"max({p},{c})**2", f"min(max({p},{c}),8)",
                           f"min({p}, {c})*(q+v)"))
        ns = {}
        exec(f"def case(xs, qs): return [sum({term} for v in xs) for q in qs]", ns)
        fn = ns["case"]
        cases.append((term, fn, fn(rows, qs)))
    with epona.install(enable_zig_jit=False):
        for term, fn, expected in cases:
            gc.collect()
            assert fn(rows, qs) == expected and hits(fn) == 1, term
