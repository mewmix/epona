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
