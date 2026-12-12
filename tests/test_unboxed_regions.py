"""Differential tests for bounded interprocedural scalar replacement."""

import gc
import random
import sys
import weakref

import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE

pytestmark = pytest.mark.skipif(
    not (CORE_AVAILABLE and HOOK_AVAILABLE and sys.version_info[:2] == (3, 12)),
    reason="CPython 3.12 guarded regions",
)


@pytest.fixture(autouse=True)
def isolated_gc():
    callbacks = gc.callbacks[:]
    gc.callbacks.clear()
    gc.collect()
    try:
        yield
    finally:
        gc.callbacks[:] = callbacks


def pair(i):
    return i + 2, i * i


def fields(values):
    x, y = values
    return {"first": x * y, "b": y + 5}


def cost(i):
    row = fields(pair(i))
    tmp = [row["first"], row["b"]]
    alias = tmp
    return alias[-1] - tmp[0]


def calculate(values):
    total = 0
    for item in values:
        total += cost(item)
    return total


def hits(fn):
    return epona.hook.code_stats(fn.__code__)["hits"]


def test_three_helpers_and_random_inputs():
    rng = random.Random(51)
    inputs = [[rng.randrange(-200, 200) for _ in range(n)] for n in range(1, 101)]
    expected = [calculate(xs) for xs in inputs]
    with epona.install(enable_zig_jit=False, loop_threshold=1) as rt:
        for xs, result in zip(inputs, expected):
            assert calculate(xs) == result
        assert hits(calculate) > 80
        assert any({"virtual:tuple", "virtual:record", "virtual:list", "inline:scalar_leaf:3"}
                   <= set(f["optimizations"]) for f in rt.stats()["tier3"]["functions"])
        for xs in ([], [2**40], [0] * 30 + [10**70]):
            assert calculate(xs) == sum(cost(i) for i in xs)


def test_helper_invalidation_and_reference_lifetime():
    ns = {}
    exec("def make(i): return i, i + 1\n"
         "def get(i): return make(i)[1]\n"
         "def run(n):\n s = 0\n for i in range(n): s += get(i)\n return s", ns)
    run = ns["run"]
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert run(100) == 5050
        assert hits(run)
        ref = weakref.ref(ns["make"])
        ns["make"].__code__ = (lambda i: (i, i * 2)).__code__
        assert run(100) == 9900
        ns["make"] = lambda i: (i, -1)
        assert run(100) == -100
        assert ref() is None


def test_gc_and_helper_monitoring():
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert calculate([1]) == 3
        before = hits(calculate)
        assert before
        gc.callbacks.append(lambda *_: None)
        assert calculate([1]) == 3
        gc.callbacks.pop()
        events = []
        tool = 4
        mon = sys.monitoring
        mon.use_tool_id(tool, "region-test")
        try:
            mon.register_callback(tool, mon.events.PY_START, lambda *a: events.append(1))
            mon.set_local_events(tool, fields.__code__, mon.events.PY_START)
            assert calculate([1]) == 3
            assert events and hits(calculate) == before
        finally:
            mon.set_local_events(tool, fields.__code__, 0)
            mon.register_callback(tool, mon.events.PY_START, None)
            mon.free_tool_id(tool)


def test_unused_exception_and_callback_replay():
    def divide(i):
        return 42 // i, i * 3

    def run(xs):
        s = 0
        for x in xs:
            s += divide(x)[1]
        return s

    calls = []

    class Number:
        def __rfloordiv__(self, x):
            calls.append(x)
            return x

        def __mul__(self, x):
            return x

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert run([1, 2]) == 9
        assert hits(run)
        with pytest.raises(ZeroDivisionError):
            run([1, 0])
        assert run([1] * 32 + [Number()]) == 99
        assert calls == [42]


def test_escape_mutation_and_identity_decline():
    def escape(x):
        for i in range(1):
            row = [x, i]
            return row

    def mutate(x):
        for i in range(1):
            row = [x, i]
            alias = row
            row[1] = x
            return alias[1]

    def project(x):
        for i in range(1):
            row = x, i
            return row[0]

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(4):
            x = int("100044")
            assert escape(x)[0] is x
            assert mutate(x) is x
            assert project(x) is x
        assert not any(hits(fn) for fn in (escape, mutate, project))


def make_reader(layout):
    def read(data):
        s = 0
        t = 0.0
        for a, b, c, d in layout.iter_unpack(data):
            s += (a - b) * c
            t += d
        return s, t
    return read


def test_differential_record_layouts_and_reinitialization():
    import struct

    layout = struct.Struct("<bHif")
    read = make_reader(layout)
    rng = random.Random(57)
    samples = [rng.randbytes(n * layout.size) for n in range(1, 48)]
    expected = [read(b) for b in samples]
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for b, (s, t) in zip(samples, expected):
            a, d = read(b)
            assert a == s and type(a) is int
            assert d.hex() == t.hex()
        assert hits(read) > 35
        assert read(b"") == (0, 0.0)
        with pytest.raises(struct.error):
            read(b"x")
        layout.__init__(">BhId")
        assert read(layout.pack(255, -4, 500, -3.5)) == (129500, -3.5)
        assert read(layout.pack(1, 2, 3, 7.5)) == (-3, 7.5)


def test_changed_buffer_and_shadowed_predicate():
    import struct

    layout = struct.Struct(">ih")
    data = layout.pack(-33, 4) * 20

    def read():
        t = 0
        for a, b in layout.iter_unpack(data):
            t += bool(a & 2 and b > 1)
        return t

    calls = []
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert read() == 20
        assert hits(read)
        data = layout.pack(2, -3) * 2
        assert read() == 0
        globals()["bool"] = lambda ok: calls.append(ok) or 7
        try:
            assert read() == 14
            assert calls == [False, False]
        finally:
            del globals()["bool"]


def test_stream_through_helpers_and_unsupported_sources():
    import struct

    layout = struct.Struct(">hh")

    def reader(data):
        result = 0
        for row in layout.iter_unpack(data):
            result += fields(row)["first"]
        return result

    data = layout.pack(-3, 4) * 7
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert reader(data) == -84
        assert hits(reader)
        calls = []

        class Custom:
            def iter_unpack(self, data):
                calls.append(data)
                return [(5, 6)]

        layout = Custom()
        assert reader(data) == 30
        assert calls == [data]


def test_unrelated_record_widths_and_float_order():
    import struct

    layout = struct.Struct(">dhB")

    def read(data):
        total = 0.0
        count = 0
        for value, x, y in layout.iter_unpack(data):
            total += value
            count += x ^ y
        return total, count

    data = b"".join(layout.pack(value, -3, 255) for value in (1e30, 1.0, -1e30, -3.5))
    expected = read(data)
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(4):
            assert read(data) == expected
        assert hits(read)


def summarize(rows):
    values = []
    for row in rows:
        if row["active"] > 0:
            values.append(row["value"] * 2 - 1)
    return sum(values), len(values)


def test_projected_record_updates_and_late_guard_misses():
    rng = random.Random(101)
    rows = [{"active": i % 2, "value": rng.randrange(-50, 100)} for i in range(256)]
    expected = summarize(rows)
    with epona.install(enable_zig_jit=False, loop_threshold=1) as rt:
        for _ in range(4):
            assert summarize(rows) == expected
        assert hits(summarize)
        assert any("virtual:append_only" in r["optimizations"] for r in rt.stats()["tier3"]["functions"])
        prev = rows[-1]["value"]
        rows[-1] = {"other": object(), "value": -19, "active": 1}
        assert summarize(rows) == (expected[0] + 2 * (-19 - prev), expected[1])
        rows[-1]["value"] = 1 << 90
        assert summarize(rows) == (expected[0] + 2 * ((1 << 90) - prev), expected[1])
        del rows[-1]["value"]
        with pytest.raises(KeyError, match="value"):
            summarize(rows)
        rows[-1]["active"] = 0
        assert summarize(rows) == (expected[0] - 2 * prev + 1, expected[1] - 1)
        assert summarize([]) == (0, 0)


def test_no_speculative_dictionary_callbacks():
    calls = []

    class Key(str):
        def __hash__(self):
            return str.__hash__(self)

        def __eq__(self, other):
            calls.append(other)
            return str.__eq__(self, other)

    class Row(dict):
        def __getitem__(self, k):
            calls.append(k)
            return super().__getitem__(k)

    rows = [{"active": 1, "value": 8}] * 200
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(4):
            assert summarize(rows) == (3000, 200)
        assert hits(summarize)
        rows[-1] = Row(active=0)
        assert summarize(rows) == (2985, 199)
        assert calls == ["active"]
        calls.clear()
        rows[-1] = {Key("active"): 1, "value": 0}
        assert summarize(rows) == (2984, 200)
        assert calls == ["active"]


def test_record_shape_and_list_escape_fall_back():
    def sizes(rows):
        total = 0
        for row in rows:
            total += len(row) + row["a"]
        return total

    def escape(rows):
        values = []
        for row in rows:
            values.append(row["a"])
        return values

    rows = [{"a": int("999"), "b": 0}] * 500
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert sizes(rows) == 500 * 1001
            assert escape(rows)[0] is rows[0]["a"]
        assert hits(sizes) == hits(escape) == 0


def test_numeric_projection_does_not_reinterpret_character_values():
    def invalid(rows):
        selected = []
        for row in rows:
            if row["active"]:
                selected.append("x")
        return sum(selected)

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            with pytest.raises(TypeError):
                invalid([{"active": 1}] * 128)
        assert not hits(invalid)


def test_projection_heterogeneous_fields_and_general_tables():
    rows = [{"active": 1, "value": i, "extra": object()} for i in range(128)]
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(4):
            assert summarize(rows) == (16128, 128)
        assert hits(summarize)
        # General-key dicts, noncompact ints and non-ints must take Python's
        # actual arithmetic path, even if their values compare equal to ints.
        for value in (True, 1.25, -(1 << 75), 1 << 30, 1 + 2j):
            rows[-1]["value"] = value
            before = hits(summarize)
            result, count = summarize(rows)
            expected = 16128 - 253 + (value * 2 - 1)
            assert type(result) is type(expected) and result == expected and count == 128
            assert hits(summarize) == before
        rows[-1] = {"active": 1, "value": 127, 5: "extra"}
        before = hits(summarize)
        assert summarize(rows) == (16128, 128)
        assert hits(summarize) == before


def test_mutation_during_callback_and_exception_order():
    rows = [{"active": 1, "value": 1} for _ in range(150)]
    calls = []

    class Mutator(int):
        def __mul__(self, rhs):
            calls.append(rhs)
            rows[-1]["value"] = 123
            return 4

    class Collision:
        def __hash__(self):
            return hash("value")

        def __eq__(self, other):
            calls.append(other)
            raise RuntimeError("equality was reached")

    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert summarize(rows) == (150, 150)
        before = hits(summarize)
        assert before
        rows[-1].pop("value")
        rows[-2]["value"] = Mutator(2)
        assert summarize(rows) == (148 + 3 + 245, 150)
        assert calls == [2]
        rows[-2] = {"active": 0, Collision(): 9}
        assert summarize(rows) == (148 + 245, 149)
        assert calls == [2]
        rows[-2]["active"] = 1
        del rows[0]["active"]
        with pytest.raises(KeyError) as exc:
            summarize(rows)
        assert exc.value.args == ("active",) and calls == [2]
        rows[0]["active"] = 1
        with pytest.raises(RuntimeError, match="equality was reached"):
            summarize(rows)
        assert calls == [2, "value"]
        assert hits(summarize) == before


def test_unicode_keys_reordered_rows_and_aliases():
    def total(rows):
        s = 0
        for row in rows:
            alias = row
            if alias["判定"]:
                s += row["π"] * 3
        return s

    repeated = {"π": 19, "判定": 1}
    rows = [repeated] * 135
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(4):
            assert total(rows) == 7695
        before = hits(total)
        assert before
        del repeated["π"]
        repeated[bytes("π", "utf-8").decode()] = -7
        assert total(rows) == -2835
        assert hits(total) == before + 1
        rows[-1] = {"判定": 0}
        assert total(rows) == -2814
        assert hits(total) == before + 1


def test_projected_identity_and_mutation_are_observable():
    def last(rows):
        for row in rows:
            value = row["a"]
        return value

    def change(rows):
        for row in rows:
            row["a"] += 1
        return row["a"]

    shared = {"a": int("23456")}
    rows = [shared] * 150
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert last(rows) is shared["a"]
            old = shared["a"]
            assert change(rows) == old + len(rows) == shared["a"]
        assert hits(last) == hits(change) == 0


@pytest.mark.parametrize("container", (list, tuple))
def test_sparse_cost_guard_is_per_invocation(container):
    rows = container({"active": int(i == 0), "value": 12} for i in range(512))
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for _ in range(3):
            assert summarize(rows) == (23, 1)
        assert not hits(summarize)
        for row in rows:
            row["active"] = 1
        gc.collect()
        assert summarize(rows) == (23 * 512, 512)
        assert hits(summarize) == 1
        for row in rows:
            row["active"] = 0
        assert summarize(rows) == (0, 0)
        assert hits(summarize) == 1


def test_differential_fields_through_helper_and_overflow():
    def weighted(rows):
        total = 0
        for row in rows:
            total += cost(row["score"])
        return total

    rng = random.Random(51)
    batches = [[{"score": rng.randrange(-300, 300)} for _ in range(n)] for n in range(128, 180)]
    expected = [weighted(rows) for rows in batches]
    with epona.install(enable_zig_jit=False, loop_threshold=1):
        for rows, result in zip(batches, expected):
            assert weighted(rows) == result
        assert hits(weighted) >= 40
        rows = batches[-1]
        rows[-1]["score"] = 2**29
        before = hits(weighted)
        assert weighted(rows) == sum(cost(r["score"]) for r in rows)
        assert hits(weighted) == before
