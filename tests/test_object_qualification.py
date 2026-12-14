"""Require real VM entry for differential and non-replay checks."""
import gc
import math
import random
import sys
import weakref
from concurrent.futures import ThreadPoolExecutor

import pytest

import epona
from epona.native_loader import hook

pytestmark = pytest.mark.skipif(
    sys.version_info[:2] != (3, 12) or not hasattr(hook, "_ovm_stats"),
    reason="requires 3.12 Object VM")


@pytest.fixture
def runtime():
    epona.uninstall()
    with epona.install(enable_object_vm=True, enable_zig_jit=False, enable_tier1=False,
                       hot_threshold=2, loop_threshold=2, telemetry_level=3) as rt:
        hook.reset_stats()
        yield rt


def hits(fn):
    return (hook.code_stats(fn.__code__) or {}).get("hits", 0)


class Box:
    def __init__(self, x):
        self.x = x


def test_numeric_identity_and_comparison_protocol(runtime):
    def observe(obj, arg):
        return obj.x, arg, obj.x is arg, obj.x == arg

    class Equal:
        def __eq__(self, other):
            return self

    for x in (float("nan"), int("12345"), Equal(), -0.0):
        before = hits(observe)
        obj = Box(x)
        for _ in range(300):
            a, b, same, comparison = observe(obj, x)
            assert a is b is x and same and comparison is (x == x)
        assert hits(observe) > before


def test_randomized_aliased_updates_and_error_order(runtime):
    def change(left, right, amount, divisor):
        left.x += amount
        right.x += 1
        return left.x / divisor, right.x < divisor

    rng = random.Random(7891)
    native = 0
    for _ in range(2000):
        x = rng.choice([rng.randrange(-10000, 10000), 2**62, 2**120, -(2**100),
                        -0., 1e-310, math.inf, -math.inf, math.nan])
        left = Box(x)
        right = left if rng.getrandbits(1) else Box(x)
        amount = rng.choice([1, 2**63, 0.5, 2**54 + 1])
        divisor = rng.choice([0, 1, 3, 2**54, -2.0, 1e-5])
        a = x + amount
        b = (a if left is right else x) + 1
        if left is right:
            a = b
        before = hits(change)
        try:
            expected = (a / divisor, b < divisor)
        except ZeroDivisionError as exc:
            with pytest.raises(ZeroDivisionError) as got:
                change(left, right, amount, divisor)
            assert got.value.args == exc.args
        else:
            assert repr(change(left, right, amount, divisor)) == repr(expected)
        assert repr((left.x, right.x)) == repr((a, b))
        native += hits(change) > before
    assert native >= 20


def test_mutation_before_exception_never_restarts(runtime):
    events = []

    class A:
        def touch(self):
            events.append("touch")

    class B:
        @property
        def answer(self):
            events.append("read")
            raise LookupError("after write")

    class C(A, B):
        def __getattribute__(self, name):
            if name == "answer":
                events.append("lookup")
            return super().__getattribute__(name)

    def run(obj):
        obj.touch()
        return obj.answer

    c = C()
    for i in range(10):
        with pytest.raises(LookupError, match="after write"):
            run(c)
        assert events == ["touch", "lookup", "read"] * (i + 1)
    assert hook._ovm_stats()["ovm_entries"] >= 5
    B.answer = 42
    c.touch = lambda: events.append("shadow")
    for _ in range(4):
        assert run(c) == 42
    assert hits(run) and events.count("shadow") == 4


def test_rebind_closure_threads_and_release(runtime):
    factor = 2

    def compute(o):
        return o.x * factor

    item = Box(4)
    for _ in range(5):
        assert compute(item) == 8
    assert hits(compute)
    factor = 11
    with ThreadPoolExecutor(4) as pool:
        assert list(pool.map(compute, [item] * 2000)) == [44] * 2000
    seen = []
    ref = weakref.ref(item)
    weakref.finalize(item, seen.append, True)
    del item
    gc.collect()
    assert ref() is None and seen == [True]


def test_bounded_backoff_and_new_shape(runtime):
    def total(rows):
        acc = 0
        for row in rows:
            acc += row.x
        return acc

    class Slow:
        @property
        def x(self):
            return 3

    bad = [Slow()] * 512
    for _ in range(1024):
        assert total(bad) == 1536
    assert hits(total)
    assert hook._ovm_stats()["ovm_skipped"] > 200
    before = hits(total)
    for i in range(32):
        cls = type("Receiver", (), {"x": i})
        rows = [cls()] * 128
        assert total(rows) == 128 * i
    assert hits(total) > before
    assert sum(r.qualname.endswith(total.__qualname__) for r in runtime.telemetry.tier3_compilations) == 1
    assert len(runtime.tier3._specialized_codes) <= runtime.config.max_compiled_per_process


def test_object_plans_obey_shared_process_budget(runtime):
    runtime.config.max_compiled_per_process = 3
    operations = []
    for i in range(16):
        namespace = {"__name__": "service"}
        exec(f"def update(box): return box.x + {i}", namespace)
        operations.append(namespace["update"])
    box = Box(4)
    for i, operation in enumerate(operations):
        for _ in range(12):
            assert operation(box) == i + 4
    assert sum(hits(fn) > 0 for fn in operations) == 3


def test_rebound_builtins_and_globals(runtime):
    builtins = {"len": len}
    ns = {"__builtins__": builtins, "scale": 2, "__name__": "work"}
    exec("def count(box): return len(box.x) * scale", ns)
    count = ns["count"]
    obj = Box([1, 2, 3])
    for _ in range(3):
        assert count(obj) == 6
    assert hits(count)
    ns["scale"] = 3
    builtins["len"] = lambda x: 42
    for _ in range(300):
        assert count(obj) == 126
    ns["len"] = lambda x: 5
    for _ in range(300):
        assert count(obj) == 15


def test_recursive_method_and_class_collection(runtime):
    class Base:
        def visit(self, n):
            if n <= 0:
                return self.x
            return self.visit(n - 1) + 1

    def call(o):
        return o.visit(8)

    for i in range(48):
        cls = type("Node", (Base,), {"x": i})
        ref = weakref.ref(cls)
        o = cls()
        for _ in range(10):
            assert call(o) == i + 8
        del o, cls
    assert hits(call)
    gc.collect()
    assert ref() is None


def test_bitwise_boolean_results_and_overflow(runtime):
    def compute(obj, a, b):
        return a & b, a | b, a ^ b, obj.x + 1, obj.x * 3, obj.x - 1

    for i in range(32):
        a, b = bool(i & 1), bool(i & 2)
        x = (2**63 - 1) if a else -(2**63)
        both, either, one, *values = compute(Box(x), a, b)
        assert both is (a & b) and either is (a | b) and one is (a ^ b)
        assert values == [x + 1, x * 3, x - 1]
    assert hits(compute)


def test_arithmetic_alias_survives_store_copy_and_return(runtime):
    def compute(obj, v):
        a = obj.x + v
        obj.x = a
        b = a
        return a, b, a is obj.x, a is b

    for x in (1.5, 10000, 2**90, float("nan")):
        before = hits(compute)
        for _ in range(300):
            obj = Box(x)
            a, b, stored, copied = compute(obj, 3)
            assert a is b is obj.x and stored and copied
        assert hits(compute) > before


def test_nonfinite_math_exception_after_mutation(runtime):
    def sine(obj):
        obj.x += 1
        return math.sin(obj.x)

    for _ in range(5):
        assert sine(Box(0.0)) == math.sin(1.0)
    assert hits(sine)
    for _ in range(10):
        with pytest.raises(ValueError) as exc:
            sine(Box(math.inf))
        assert exc.value.args == ("math domain error",)
