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
