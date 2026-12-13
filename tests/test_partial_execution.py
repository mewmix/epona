"""Differential checks for the one-way, empty-stack prefix handoff."""
import gc
import math
import random
import struct
import sys
import weakref

import pytest

import epona
from epona.native_loader import HOOK_AVAILABLE, hook

pytestmark = pytest.mark.skipif(
    not HOOK_AVAILABLE or sys.version_info[:2] != (3, 12), reason="3.12 frame adapter"
)


def make(suffix="return finish(z)", count=96, before=""):
    namespace = {"finish": lambda x: x, "__builtins__": dict(vars(__import__("builtins")))}
    expression = "base" + " + x * y" * (count // 2)
    exec(f"def fn(x, y):\n    {before}base = x * y\n    z = ({expression}) / y\n    {suffix}",
         namespace)
    return namespace["fn"]


def install():
    return epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                         enable_partial_execution=True, admission_diagnostics=True)


def hits():
    return hook.partial_stats()["transitions"]


def warm(fn):
    before = hits()
    for _ in range(1050):
        fn(2., 3.)
    assert hits() > before


@pytest.fixture(autouse=True)
def shutdown():
    yield
    epona.uninstall()


def test_bitwise_and_randomized():
    rng = random.Random(113)
    points = [(rng.uniform(-1e30, 1e30), rng.uniform(-1e30, 1e30)) for _ in range(1000)]
    points += [(x, y) for x in (-0., 0., math.nan, -math.inf, math.inf, 1e308, 5e-324)
               for y in (1., -1., 3.)]
    fn = make()
    expected = [struct.pack("d", fn(x, y)) for x, y in points]
    install()
    warm(fn)
    before = hits()
    assert [struct.pack("d", fn(x, y)) for x, y in points] == expected
    assert hits() - before >= 990


def test_identity_uninitialized_and_callback_frame():
    fn = make("return finish(z), z, x, y")
    install()
    warm(fn)
    frames = []

    def inspect(value):
        frame = sys._getframe(1)
        assert frame.f_code is fn.__code__
        assert frame.f_locals["z"] is value
        frames.append(frame)
        return value

    fn.__globals__["finish"] = inspect
    point = float("12.75")
    before = hits()
    result = fn(point, point)
    assert hits() == before + 1
    assert result[0] is result[1]
    assert result[2] is result[3] is point
    assert len(frames) == 1 and frames[0].f_locals["base"] == point * point
    frames.clear()


def test_late_failure_and_exception_context():
    fn = make()
    install()
    warm(fn)
    events = []

    def fail(value):
        events.append(value)
        raise LookupError(value)

    fn.__globals__["finish"] = fail
    start = hook.partial_stats()
    with pytest.raises(ZeroDivisionError):
        fn(1., 0.)
    assert events == []
    assert hook.partial_stats()["vm_deopts"] == start["vm_deopts"] + 1
    try:
        raise RuntimeError("outer")
    except RuntimeError as outer:
        with pytest.raises(LookupError) as raised:
            fn(2., 3.)
        assert raised.value.__context__ is outer
        assert raised.value.__traceback__.tb_next.tb_frame.f_code is fn.__code__
    assert events == [98.]
    assert hits() == start["transitions"] + 1


def test_rebinding_recursion_class_and_reinstall():
    fn = make()
    install()
    warm(fn)
    events = []

    class Finish:
        def __call__(self, x):
            events.append(x)
            fn.__globals__["finish"] = lambda y: (events.append(y), y)[1]
            return fn(3., 4.)

    cb = Finish()
    fn.__globals__["finish"] = cb
    before = hits()
    assert fn(1., 2.) == 147.
    assert events == [49., 147.] and hits() == before + 2
    Finish.__call__ = lambda self, value: 4
    del fn.__globals__["finish"]
    builtins = fn.__globals__["__builtins__"]
    builtins["finish"] = cb
    assert fn(2., 3.) == 4
    builtins["finish"] = lambda x: -x
    assert fn(2., 3.) == -98.
    del builtins["finish"]
    with pytest.raises(NameError):
        fn(2., 3.)
    fn.__globals__["finish"] = lambda value: epona.uninstall()
    assert fn(1., 2.) is None
    fn.__globals__["finish"] = lambda x: x
    before = hits()
    assert fn(1., 2.) == 49. and hits() == before
    install()
    warm(fn)
    fn.__code__ = (lambda x, y: (x, y)).__code__
    assert fn(1., 2.) == (1., 2.)


def test_early_rejection_finalizers_and_ownership():
    fn = make()
    install()
    warm(fn)
    events = []

    class Number(float):
        def __mul__(self, y):
            events.append(y)
            return float(self) * y

    obj = Number(2.)
    ref = weakref.ref(obj)
    weakref.finalize(obj, events.append, "released")
    before = hits()
    assert fn(obj, 3.) == 98.
    assert events == [3.] * 49 and hits() == before
    del obj
    gc.collect()
    assert ref() is None and events[-1] == "released"
    for x in (2**63, 2**128):
        assert fn(x, 1) == float(x * 49)
    with pytest.raises(OverflowError):
        fn(2**2000, 1)
    value = float("12.25")
    counts = sys.getrefcount(fn), sys.getrefcount(fn.__code__), sys.getrefcount(value)
    for _ in range(10000):
        fn(value, value)
    assert counts == (sys.getrefcount(fn), sys.getrefcount(fn.__code__), sys.getrefcount(value))


@pytest.mark.parametrize("setter", [sys.settrace, sys.setprofile])
def test_instrumentation(setter):
    fn = make()
    install()
    warm(fn)
    events = []

    def trace(frame, event, arg):
        if frame.f_code is fn.__code__:
            events.append(event)
        return trace

    before = hits()
    setter(trace)
    try:
        assert fn(2., 3.) == 98.
    finally:
        setter(None)
    assert events.count("call") == 1 and "return" in events and hits() == before


def test_ineligible_and_disabled():
    fn = make()
    epona.install(enable_zig_jit=False)
    before = hits()
    for _ in range(1100):
        assert fn(2., 3.) == 98.
    epona.uninstall()
    install()
    for bad in (make(count=4), make(before="alias = x; "),
                make("return finish(z) if x else None"),
                make("try:\n        return finish(z)\n    finally:\n        pass")):
        expected = bad(2., 3.)
        for _ in range(1100):
            assert bad(2., 3.) == expected
    assert hits() == before


def test_uninitialized_suffix():
    fn = make("return finish(z) + missing\n    missing = 0")
    install()
    before = hits()
    for _ in range(1050):
        with pytest.raises(UnboundLocalError):
            fn(1., 2.)
    assert hits() > before


def test_dynamic_effect_and_dead_locals():
    fn = make("finish(z)\n    return x, y")
    runtime = install()
    warm(fn)
    report = runtime.analyze(fn, 1., 2.)
    assert report["dispatch_mode"] == "ir-vm-prefix"
    assert report["materialized_locals"] == 2
    events = []

    def callback(z):
        events.append((z, dict(sys._getframe(1).f_locals)))

    fn.__globals__["finish"] = callback
    before = hits()
    assert fn(1., 2.) == (1., 2.)
    assert events == [(49., dict(x=1., y=2., base=2., z=49.))]
    assert hits() == before + 1


def test_local_monitoring():
    fn = make()
    install()
    warm(fn)
    m = sys.monitoring
    tool = 4
    events = []
    m.use_tool_id(tool, "partial-execution-test")
    try:
        m.register_callback(tool, m.events.LINE, lambda code, line: events.append(line))
        m.set_local_events(tool, fn.__code__, m.events.LINE)
        before = hits()
        assert fn(2., 3.) == 98.
        assert events and hits() == before
    finally:
        m.set_local_events(tool, fn.__code__, 0)
        m.register_callback(tool, m.events.LINE, None)
        m.free_tool_id(tool)


def test_upstream_frame_when_available():
    water = pytest.importorskip("chemicals.iapws")
    points = [(649. + i * .001, 22.6e6) for i in range(50)]
    expected = [water.iapws97_region3_rho(*p) for p in points]
    install()
    for _ in range(1050):
        water.iapws97_region3_rho(*points[0])
    before = hits()
    assert [water.iapws97_region3_rho(*p) for p in points] == expected
    assert hits() > before


def test_repeated_vm_miss_stops_retrying():
    fn = make()
    install()
    warm(fn)
    before = hook.partial_stats()
    for _ in range(80):
        with pytest.raises(ZeroDivisionError):
            fn(1., 0.)
    assert hook.partial_stats()["vm_deopts"] - before["vm_deopts"] == 16
    assert fn(2., 3.) == 98.
    assert hits() == before["transitions"]


def test_upstream_dynamic_backend_when_available():
    water = pytest.importorskip("chemicals.iapws")
    pytest.importorskip("mpmath")
    fn = water.iapws97_region3_n
    args = (649., 22.6e6)
    native_float = fn(*args)
    try:
        water.use_mpmath_backend()
        expected = fn(*args)
        runtime = install()
        for _ in range(1050):
            result = fn(*args)
        assert type(result) is type(expected) and result == expected
        assert runtime.tier3.admission(fn.__code__)["native_hits"] > 0
        water.reset_backend()
        assert fn(*args) == native_float
    finally:
        water.reset_backend()


def test_random_programs_materialize_every_slot():
    rng = random.Random(43841)
    programs = []
    for size in (1, 3, 8, 9, 13, 16):
        names = ["x", "y"]
        lines = ["def compute(x, y):"]
        for index in range(size):
            expression = rng.choice(names)
            for _ in range(1 + 160 // size):
                op = rng.choice("+-*/")
                operand = "y" if op in "*/" else rng.choice(names)
                expression = f"({expression} {op} {operand})"
            slot = f"slot{index}"
            lines.append(f"    {slot} = {expression}")
            names.append(slot)
        lines.append(f"    return finish({', '.join(names)})")
        ns = {"finish": lambda *values: tuple(struct.pack("d", v) for v in values)}
        exec("\n".join(lines), ns)
        fn = ns["compute"]
        samples = [(rng.uniform(-1., 1.), rng.uniform(.75, 1.25)) for _ in range(100)]
        programs.append((fn, samples, [fn(*p) for p in samples]))
    install()
    for fn, samples, expected in programs:
        warm(fn)
        before = hits()
        assert [fn(*p) for p in samples] == expected
        assert hits() > before


def test_capsule_cannot_supply_an_arbitrary_resume_offset():
    from epona.tier3.partial import prepare_prefix

    fn = make()
    other = make(count=120)
    install()
    capsule, _, _ = prepare_prefix(fn.__code__, (1., 2.), 1024)
    with pytest.raises(ValueError, match="boundary"):
        hook.attach_native_capsule(other.__code__, capsule, other.__globals__, other.__builtins__,
                                   arg_types=(float, float))
