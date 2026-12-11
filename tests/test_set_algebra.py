import itertools
import random
import struct
import sys

import pytest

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
