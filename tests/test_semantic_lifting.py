import gc
import sys

import pytest
import epona
from epona.native_loader import hook

pytestmark = pytest.mark.skipif(sys.version_info < (3, 12), reason="PEP 709 generator admission")


@pytest.fixture(autouse=True)
def isolated_gc():
    callbacks = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = callbacks


def hits(fn):
    return (hook.code_stats(fn.__code__) or {}).get("hits", 0)


def scalar(rows):
    return sum(x*x for x in rows),


def nested(rows):
    return sum(r["outer"][1] for r in rows)


def grouped(rows, probes):
    return [sum((r["value"]-q)**2 for r in rows) for q in probes]


def triples(rows):
    return sum(k for _, _, k in rows)


def distance(x,y):
    """Terminal conversion stays in CPython."""
    if len(x) != len(y):
        raise ValueError("length mismatch")
    return sum((a-b)**2 for a,b in zip(x,y))**0.5


# Keep the upstream assertion bytecode intact under pytest rewriting.
exec("""def dot(x,y):
    'Inner product'
    assert len(x) == len(y), "mismatch"
    return sum(a*b for a,b in zip(x,y))
""")


def truncate(x,y):
    return sum(a*b for a,b in zip(x,y))


def test_single_and_record_projections():
    values = [-(1 << 62), (1 << 62)-1, -1, 0, 1, 1]*110
    records = [{"outer": (object(),x), "value": x} for x in values]
    cases = [(scalar,(values,)), (nested,(records,)), (grouped,(records,values[:64])),
             (triples,([(None, "tag", v) for v in values],)), (dot,(values,values)),
             (distance,(values,values[::-1])), (truncate,(values+[None],values))]
    answers = [fn(*args) for fn,args in cases]
    with epona.install(enable_zig_jit=False):
        for (fn,args),answer in zip(cases,answers):
            gc.collect()
            result = fn(*args)
            assert type(result) is type(answer) and result == answer and hits(fn) == 1
        records[-1]["outer"] = (False, 3)
        assert nested(records) == answers[1]+2
        del records[-1]["outer"]
        with pytest.raises(KeyError, match="outer"):
            nested(records)
        with pytest.raises(AssertionError, match="mismatch"):
            dot(values, values+[1])
        with pytest.raises(ValueError, match="length mismatch"):
            distance(values, values+[1])
        assert scalar([]) == (0,)
        assert distance([-(1<<63)]*640,[(1<<63)-1]*640) == (640*((1<<64)-1)**2)**0.5
        assert hits(distance) == 1


def test_late_miss_does_not_consume_or_compare():
    effects = []

    class Key(str):
        def __eq__(self, other):
            effects.append(other)
            return str.__eq__(self, other)
        __hash__ = str.__hash__

    class Sub(list):
        def __iter__(self):
            effects.append("iterate")
            return super().__iter__()

    rows = [{"outer": ("x",2)}]*600
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert nested(rows) == 1200 and hits(nested) == 1
        rows[-1] = {Key("outer"): ("x",5)}
        assert nested(rows) == 1203 and effects == ["outer"]
        assert hits(nested) == 1
        assert scalar(Sub([1]*600)) == (600,)
        assert effects[-1] == "iterate"
        it = iter([3]*600)
        assert scalar(it) == (5400,) and list(it) == []
        assert scalar([1.5]*600) == (1350.,)
        assert scalar([1<<100]*600) == (600*(1<<200),)


def test_zip_shadow():
    values = list(range(600))
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert truncate(values,values) == sum(i*i for i in values)
        assert hits(truncate) == 1
        globals()["zip"] = lambda a,b: [(2,3)]
        try:
            assert truncate(values,values) == 6
        finally:
            del globals()["zip"]


def positions(xs):
    return sum(i*v for i,v in enumerate(xs))


def test_repeatable_domains():
    import struct
    values = list(range(1024))
    domains = [range(1023,-1,-1), memoryview(bytes(range(256))*4),
               memoryview(struct.pack("1024q",*values)).cast("q")]
    d = dict(enumerate(values))
    if sys.version_info[:2] == (3,12):
        domains.extend((d.keys(),d.values()))
    answers = [scalar(x) for x in domains]
    with epona.install(enable_zig_jit=False):
        for i,(x,expected) in enumerate(zip(domains,answers)):
            gc.collect()
            assert scalar(x) == expected and hits(scalar) == i+1
        if sys.version_info[:2] == (3,12):
            d[0] = 5
            assert scalar(d.values()) == (answers[-1][0]+25,)
        old = hits(scalar)
        assert scalar(memoryview(bytearray(1024))) == (0,)
        assert scalar(memoryview(bytes(2048))[::2]) == (0,)
        assert hits(scalar) == old
        domains[1].release()
        with pytest.raises(ValueError):
            scalar(domains[1])
        gc.collect()
        assert positions(values) == sum(v*v for v in values)
        assert hits(positions) == 1


def membership(rows, probes):
    return sum(1 for q in probes if q in rows)


def test_prefix_estimate_no_python_comparisons():
    comparisons = []

    class Probe(int):
        def __eq__(self, other):
            comparisons.append(other)
            return int.__eq__(self, other)

    rows = list(range(2048))
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert membership(rows, [1]*256) == 256 and hits(membership) == 0
        assert membership(rows, [Probe(2)]*256) == 256
        assert comparisons == [0, 1, 2]*256 and hits(membership) == 0
        gc.collect()
        assert membership(rows, [1]*255+[-1]) == 255 and hits(membership) == 1


def test_record_and_descriptor_boundaries():
    from collections import namedtuple
    events = []

    class Row(namedtuple("Base", "first second value")):
        def __iter__(self):
            events.append("unpack")
            return super().__iter__()

    class Slotted:
        __slots__ = ("_value",)

        @property
        def value(self):
            events.append("property")
            return self._value

    def attributes(rows):
        return sum(r.value for r in rows)

    item = Slotted()
    item._value = 7
    plain = [(None,"x",1)]*600
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert triples(plain) == 600
        start = hits(triples)
        assert triples(plain[:-1]+[Row(0,0,5)]) == 604
        assert events == ["unpack"] and hits(triples) == start
        with pytest.raises(ValueError):
            triples(plain[:-1]+[(1,2)])
        assert attributes([item]*600) == 4200
        assert hits(attributes) == 0 and events == ["unpack"]+["property"]*600


def test_lifted_child_instrumentation_and_width():
    values = list(range(512))
    expected = scalar(values)
    child = next(c for c in scalar.__code__.co_consts if type(c) is type(scalar.__code__))
    calls = []

    def trace(frame,event,arg):
        if frame.f_code is child and event == "call":
            calls.append(event)
        return trace

    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert scalar(values) == expected
        start = hits(scalar)
        old = sys.gettrace()
        try:
            sys.settrace(trace)
            assert scalar(values) == expected
        finally:
            sys.settrace(old)
        assert calls and hits(scalar) == start
        if sys.monitoring.get_tool(4) is None:
            mon = sys.monitoring
            mon.use_tool_id(4, "epona-child-check")
            try:
                mon.register_callback(4, mon.events.PY_RESUME, lambda *args: calls.append("resume"))
                mon.set_local_events(4, child, mon.events.PY_RESUME)
                assert scalar(values) == expected
                assert calls.count("resume") == len(values) and hits(scalar) == start
            finally:
                mon.set_local_events(4, child, 0)
                mon.register_callback(4, mon.events.PY_RESUME, None)
                mon.free_tool_id(4)
        high = range(1<<120,(1<<120)+512)
        assert scalar(high) == (sum(x*x for x in high),)
        assert hits(scalar) == start


def test_seeded_projection_parity():
    import random

    rng = random.Random(14159)
    cases = []
    for size in (0, 1, 511, 512, 513, 1024):
        # Mix repeated, boundary and wide inputs. Compute all expectations
        # outside the active runtime, including results of Python fallback.
        for bits in (3, 31, 63, 91):
            xs = [rng.randrange(-(1 << bits), 1 << bits) for _ in range(size)]
            ys = tuple(reversed(xs))
            rows = [{"value": x, "outer": ("label", x)} for x in xs]
            for fn, args in (
                (scalar, (xs,)), (positions, (ys,)), (nested, (rows,)),
                (grouped, (rows, xs[:32])), (distance, (xs, ys)),
                (truncate, (xs, ys[1:])), (dot, (xs, ys)),
            ):
                cases.append((fn, args, fn(*args)))
    with epona.install(enable_zig_jit=False):
        for fn, args, expected in cases:
            result = fn(*args)
            assert type(result) is type(expected)
            assert result == expected, (fn, len(args[0]))


def test_batched_projection_rechecks_each_row_before_running():
    effects = []

    class Record(dict):
        def __getitem__(self, key):
            effects.append(key)
            return super().__getitem__(key)

    rows = [{"value": 1} for _ in range(1024)]
    queries = [2]*64
    with epona.install(enable_zig_jit=False):
        gc.collect()
        assert grouped(rows, queries) == [1024]*64 and hits(grouped) == 1
        rows[0] = Record(value=5)
        del rows[-1]["value"]
        with pytest.raises(KeyError) as exc:
            grouped(rows, queries)
        assert exc.value.args == ("value",) and effects == ["value"]
        rows[-1]["value"] = 4
        assert grouped(rows, queries) == [1035]*64
        assert effects == ["value"]*65 and hits(grouped) == 1
