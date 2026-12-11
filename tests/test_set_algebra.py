import itertools
import gc
import random
import struct
import sys

import pytest

import epona
from epona.native_loader import core, hook


pytestmark = pytest.mark.skipif(not hasattr(hook, "_prepare_set_rows"),
                                reason="native set snapshot adapter unavailable")


def read_rows(snapshot, dense):
    universe, count, words, raw_offsets, data = core._set_rows_layout(snapshot)
    offsets = struct.unpack(f"={count + 1}I", raw_offsets)
    if dense:
        values = struct.unpack(f"={count * words}Q", data)
        rows = [{j for j in range(universe) if row[j // 64] & (1 << (j % 64))}
                for i in range(count) for row in [values[i * words:(i + 1) * words]]]
    else:
        values = struct.unpack(f"={offsets[-1]}I", data)
        rows = [set(values[a:b]) for a, b in itertools.pairwise(offsets)]
    assert set().union(*rows) == set(range(universe))
    assert list(map(len, rows)) == [b - a for a, b in itertools.pairwise(offsets)]
    return rows


@pytest.mark.parametrize("dense", [False, True])
@pytest.mark.parametrize("rows", [
    [], [set(), frozenset()],
    [{"ab", "é", "\ud800"}, frozenset({"".join(["a", "b"]), "e\u0301", "\ud800"})],
    [{b"a\0b", b"\xff", b""}, frozenset({bytes(bytearray(b"a\0b")), b"a"})],
    [{False, True, -1, -(1 << 63), (1 << 63) - 1}, frozenset({0, 1, -2, sys.hash_info.modulus})],
    [set(range(131)), frozenset(range(63, 257)), {128, 256}],
])
def test_snapshot_preserves_incidence(rows, dense):
    result = read_rows(hook._prepare_set_rows(tuple(rows), dense), dense)
    for i, j in itertools.product(range(len(rows)), repeat=2):
        assert len(result[i] & result[j]) == len(rows[i] & rows[j])


@pytest.mark.parametrize("dense", [False, True])
def test_snapshot_is_numeric_and_invocation_local(dense):
    key = "a value that is unlikely to be interned".split()[2]
    mutable = set(range(500))
    mutable.difference_update(range(2, 499))
    a = [{key}, frozenset({key})]
    refs = sys.getrefcount(key)
    snapshot = hook._prepare_set_rows(a, dense)
    assert sys.getrefcount(key) == refs
    a[0].clear()
    a.append({key})
    assert list(map(len, read_rows(snapshot, dense))) == [1, 1]
    assert list(map(len, read_rows(hook._prepare_set_rows(a, dense), dense))) == [0, 1, 1]
    assert list(map(len, read_rows(hook._prepare_set_rows([mutable], dense), dense))) == [3]


def test_snapshot_rejects_unsupported_inputs_without_dispatching_user_code():
    class Row(set):
        def __iter__(self):
            pytest.fail("set subclass iterated")

    class Rows(list):
        def __getitem__(self, key):
            pytest.fail("list subclass indexed")

    class Key(str):
        fail = False

        def __hash__(self):
            if self.fail:
                pytest.fail("key subclass hashed")
            return super().__hash__()

    key = Key("a")
    custom = {key}
    key.fail = True
    for values in (Rows([set()]), [Row()], [custom], [{1.0}], [{10**100}], [{"a"}, {b"a"}],
                   [{sys.hash_info.modulus * i for i in range(80)}]):
        assert hook._prepare_set_rows(values, True) is None


@pytest.mark.parametrize("format, vector, mode", [(True, False, 0), (True, True, 0),
                                                    (False, True, 0), (False, True, 1),
                                                    (False, True, 2), (False, True, 3)])
def test_batched_algebra(format, vector, mode):
    rng = random.Random(2729)
    rows = [set(), {0, 1, 2}, frozenset({False, True}), set(range(600))]
    rows.extend(set(rng.sample(range(700), n)) for n in (1, 64, 65, 129, 400, 530))
    pairs = [(-1, -1), [False, True], (-2, 3), (-2, 3)]
    pairs.extend(itertools.product(range(len(rows)), repeat=2))
    plan = core._set_pairs(pairs, len(rows))
    snapshot = hook._prepare_set_rows(rows, format)
    operations = (lambda a, b: len(a & b), lambda a, b: len(a | b), lambda a, b: len(a ^ b),
                  lambda a, b: len(a - b), set.isdisjoint, set.issubset, set.issuperset)
    for op, fn in enumerate(operations):
        if op >= 4:
            expected = [fn(set(rows[a]), rows[b]) for a, b in pairs]
        else:
            expected = [fn(rows[a], rows[b]) for a, b in pairs]
        result = core._set_batch(snapshot, plan, op, vector, mode)
        assert result == expected
        assert all(type(x) is (bool if op >= 4 else int) for x in result)


def test_batched_pair_guards():
    class Index(int):
        pass

    for pairs in ([(1, 0)], [(0, -2)], [(2**100, 0)], [(Index(0), 0)], [(0, 0, 0)], iter([(0, 0)])):
        assert core._set_pairs(pairs, 1) is None
    empty = hook._prepare_set_rows([], True)
    assert core._set_batch(empty, core._set_pairs([], 0)) == []
    snapshot = hook._prepare_set_rows([set()], True)
    assert core._set_batch(snapshot, core._set_pairs([(0, 0)], 1)) == [0]
    with pytest.raises(ValueError):
        core._set_batch(snapshot, core._set_pairs([], 0))
    with pytest.raises(ValueError):
        core._set_batch(snapshot, core._set_pairs([], 1), 7)


def test_admission_accounts_for_work_and_rejects_single_use():
    rows = [set(range(i, i + 200)) for i in range(64)]
    assert hook._set_admission(rows, [(0, 1)], 0) is None
    pairs = list(itertools.combinations(range(len(rows)), 2))
    prep, stock = hook._set_admission(rows, pairs, 0)
    assert prep < stock * 0.65
    assert hook._set_admission(rows, [(-len(rows) - 1, 1)] * 16, 0) is None


@pytest.mark.parametrize("mode", [0, 4, 5])
def test_incidence_gram_preserves_order_diagonal_and_duplicates(mode):
    rng = random.Random(1729)
    rows = [{0, 1, 2} | set(rng.sample(range(3, 250), 12)) for _ in range(48)]
    rows += [set(), {999}]
    pairs = [(4, 7), (7, 4), (3, 3), (-1, -1), (-2, 4), (0, 1), (4, 7)]
    pairs.extend((rng.randrange(len(rows)), rng.randrange(len(rows))) for _ in range(650))
    snapshot = hook._prepare_set_rows(rows, False)
    batch = core._set_pairs(pairs, len(rows))
    assert core._set_batch(snapshot, batch, 0, True, mode) == [len(rows[i] & rows[j]) for i, j in pairs]


def test_dag_bitset_unions_with_exact_cycle_fallback():
    nx = pytest.importorskip("networkx")
    rng = random.Random(1729)
    graph = nx.DiGraph()
    graph.add_nodes_from(range(137))
    graph.add_edges_from((a, b) for a, b in itertools.combinations(range(136), 2) if rng.random() < 0.035)
    expected = {node: len(nx.descendants(graph, node)) for node in graph}
    assert core._dag_descendant_counts(graph._succ) == expected
    assert core._dag_descendant_counts({}) == {}
    graph.add_edge(136, 136)
    assert core._dag_descendant_counts(graph._succ) is core.GUARD_FALLBACK
    graph.remove_edge(136, 136)
    a, b = next(iter(graph.edges))
    graph.add_edge(b, a)
    assert core._dag_descendant_counts(graph._succ) is core.GUARD_FALLBACK
    assert core._dag_descendant_counts({0: {1: {}}}) is core.GUARD_FALLBACK


def overlap(sets, pairs):
    return [len(sets[i] & sets[j]) for i, j in pairs]


def loop_overlap(sets, pairs):
    result = []
    for i, j in pairs:
        result.append(len(sets[i] & sets[j]))
    return result


def union_sizes(sets, pairs):
    return [len(sets[i] | sets[j]) for i, j in pairs]


def intersection_sizes(sets, pairs):
    return [len(sets[i].intersection(sets[j])) for i, j in pairs]


def disjoint(sets, pairs):
    return [sets[i].isdisjoint(sets[j]) for i, j in pairs]


def subsets(sets, pairs):
    return [sets[i].issubset(sets[j]) for i, j in pairs]


def escaping(sets, pairs):
    return [sets[i] & sets[j] for i, j in pairs]


def hits(fn):
    return (hook.code_stats(fn.__code__) or {}).get("hits", 0)


@pytest.fixture
def isolated_gc_callbacks():
    # Hypothesis installs a process-wide timing callback during its tests.
    # Exercise the native path without third-party hooks, then check fallback
    # with an explicitly installed callback and restore the original hooks.
    original = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = original


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires inlined comprehensions")
def test_transparent_set_regions_and_lab_inspection(isolated_gc_callbacks):
    rows = [set(range(i, i + 100)) for i in range(12)]
    pairs = list(itertools.product(range(len(rows)), repeat=2)) * 24
    functions = (overlap, loop_overlap, union_sizes, intersection_sizes, disjoint, subsets)
    expected = [fn(rows, pairs) for fn in functions]
    gc.collect()
    with epona.install(enable_zig_jit=False, enable_disk_cache=False) as runtime:
        for fn, reference in zip(functions, expected):
            for _ in range(8):
                assert fn(rows, pairs) == reference
            assert hits(fn) >= 1, (fn.__name__, hook.code_stats(fn.__code__), gc.get_count(),
                                   runtime.stats()["tier3"]["functions"])
        inspection = runtime.tier3.analyze_callable(overlap, (rows, pairs))
        assert inspection["representation"] == "dense"
        assert inspection["estimated_preparation_ns"] > 0
        assert inspection["native_backend"].startswith("Zig")
        for _ in range(4):
            assert type(escaping(rows, pairs)[0]) is set
        assert hits(escaping) == 0


@pytest.mark.skipif(sys.version_info < (3, 12), reason="requires inlined comprehensions")
def test_transparent_set_region_guards_and_mutation(isolated_gc_callbacks):
    rows = [set(range(i, i + 100)) for i in range(16)]
    pairs = [(-1, 0), (True, False), [0, 1], (0, 1)] * 256
    gc.collect()
    with epona.install(enable_zig_jit=False, enable_disk_cache=False) as runtime:
        for _ in range(8):
            assert overlap(rows, pairs) == [len(rows[i].intersection(rows[j])) for i, j in pairs]
        previous = hits(overlap)
        assert previous > 0, (hook.code_stats(overlap.__code__), gc.get_count(), runtime.stats()["tier3"]["functions"])
        rows[0].clear()
        rows[0].update(range(16, 116))
        pairs[0] = (0, 0)
        assert overlap(rows, pairs)[0] == 100
        assert hits(overlap) > previous
        previous = hits(overlap)
        assert overlap(rows, [(0, 0)]) == [100]
        assert hits(overlap) == previous

        gc.callbacks.append(lambda *_: None)
        try:
            assert overlap(rows, pairs)[0] == 100
            assert hits(overlap) == previous
        finally:
            gc.callbacks.pop()

        class TrackingSet(set):
            def __and__(self, other):
                events.append("and")
                return {None}

        events = []
        rows[0] = TrackingSet(rows[0])
        assert overlap(rows, pairs)[0] == 1
        assert events and hits(overlap) == previous
        rows[0] = set(rows[0])
        broken = list(pairs)
        broken[55] = (16, 0)
        with pytest.raises(IndexError, match="list index out of range"):
            overlap(rows, broken)
        assert hits(overlap) == previous

        expected = [91] * len(pairs)
        original = overlap.__globals__.get("len")
        overlap.__globals__["len"] = lambda _: 91
        try:
            assert overlap(rows, pairs) == expected
        finally:
            if original is None:
                del overlap.__globals__["len"]
            else:
                overlap.__globals__["len"] = original
