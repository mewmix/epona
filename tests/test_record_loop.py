from dataclasses import dataclass
import gc
import struct
import sys

import pytest

import epona

pytestmark = pytest.mark.skipif(
    not hasattr(epona.hook, "_record_loop"), reason="3.12 record adapter required"
)


@dataclass
class Item:
    amount: float
    units: int
    enabled: bool = True

    def cost(self):
        return self.amount * self.units


@dataclass(slots=True)
class Slot:
    amount: float
    units: int
    enabled: bool = True


def bill(rows):
    value = 0.0
    for item in rows:
        price = item.cost()
        if item.enabled:
            price *= 0.75
        value += price
    return value


def total(rows):
    result = 0.0
    for row in rows:
        if not row.enabled:
            continue
        result += row.amount * row.units
    return result


def balance(rows):
    value = 0.0
    for row in rows:
        if row["active"]:
            value += row["x"] / row["y"]
    return value


def mean(rows):
    result = weight = 0.0
    for x, w in rows:
        result += x * w
        weight += w
    return result / weight


def hits(fn):
    return epona.hook.code_stats(fn.__code__)["hits"]


@pytest.fixture
def runtime():
    # Hypothesis may have left a timing callback installed. Qualify both
    # domains explicitly, as in the guarded region and JSON suites.
    callbacks = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        gc.collect()
        with epona.install(enable_record_loops=True, enable_zig_jit=False) as active:
            yield active
    finally:
        gc.callbacks[:] = callbacks


def warm(fn, rows):
    for _ in range(6):
        result = fn(rows)
    assert hits(fn) > 0
    return result


@pytest.mark.parametrize("cls", [Item, Slot])
def test_read_mutation_aliasing_and_deletion(runtime, cls):
    row = cls(2.5, 2)
    rows = [row] * 200
    before = sys.getrefcount(row)
    assert warm(total, rows) == 1000
    row.amount = -0.75
    assert total(rows) == -300
    assert sys.getrefcount(row) == before
    del row.amount
    with pytest.raises(AttributeError):
        total(rows)


def test_shadow_and_replace_method(runtime, monkeypatch):
    rows = [Item(2.0, 3) for _ in range(200)]
    assert warm(bill, rows) == 900
    calls = []
    rows[-1].cost = lambda: calls.append(1) or 10.0
    assert bill(rows) == 903 and calls == [1]
    del rows[-1].cost
    monkeypatch.setattr(Item, "cost", lambda self: 8.0)
    assert bill(rows) == 1200


def test_change_code_in_place(runtime, monkeypatch):
    rows = [Item(2.0, 3)] * 200
    assert warm(bill, rows) == 900
    monkeypatch.setattr(Item.cost, "__code__", (lambda self: 4.0).__code__)
    assert bill(rows) == 600


def test_descriptor_and_subclass(runtime, monkeypatch):
    calls = []

    class Special(Item):
        def __getattribute__(self, name):
            calls.append(name)
            return super().__getattribute__(name)

    rows = [Item(2.0, 3)] * 200
    assert warm(total, rows) == 1200
    rows[-1] = Special(3.0, 4)
    assert total(rows) == 1206
    assert calls == ["enabled", "amount", "units"]
    rows[-1] = rows[0]
    monkeypatch.setattr(Item, "amount", property(lambda self: 1.5), raising=False)
    assert total(rows) == 900


def test_dict_order_skipped_arms_and_first_exception(runtime):
    row = {"x": 3.0, "active": True, "y": 2, "note": None}
    rows = [row] * 200
    assert warm(balance, rows) == 300
    rows[1] = dict(reversed(list(row.items())))
    rows[2] = {"active": False, "y": 0}
    assert balance(rows) == 298.5
    rows[1]["y"] = 0
    rows[3] = {}
    with pytest.raises(ZeroDivisionError, match="float division by zero"):
        balance(rows)
    assert list(row) == ["x", "active", "y", "note"]


def test_dict_key_collision_only_once(runtime):
    calls = []

    class Key:
        def __hash__(self):
            return hash("x")

        def __eq__(self, other):
            calls.append(other)
            return True

    rows = [dict(x=4.0, active=True, y=2)] * 200
    assert warm(balance, rows) == 400
    rows[-1] = {Key(): 6, "active": True, "y": 3.0}
    assert balance(rows) == 400 and calls == ["x"]


def test_tiny_before_large_and_tuple_guard(runtime):
    for _ in range(256):
        assert mean([(2.0, 3)]) == 2.0
    rows = [(3.0, 2)] * 200
    assert warm(mean, rows) == 3
    rows[-1] = (1.0,)
    with pytest.raises(ValueError):
        mean(rows)
    with pytest.raises(ZeroDivisionError):
        mean([(1.0, 0.0)] * 200)


def test_identity_and_effectful_loops_decline(runtime):
    def last(rows):
        out = 0.0
        for row in rows:
            out = row.amount
        return out

    def mutate(rows):
        out = 0.0
        for row in rows:
            row.amount += 1
            out += row.amount
        return out

    rows = [Item(1.5, 1)] * 200
    for i in range(5):
        assert last(rows) is rows[-1].amount
        mutate(rows)
        assert rows[-1].amount == 1.5 + (i + 1) * 200


def test_order_and_nonfinite_values(runtime):
    rows = [(1e25, 1.0), (1.0, 1.0), (-1e25, 1.0), (3.0, 1.0)] * 50
    assert warm(mean, rows) == 3 / 200
    for value in (-0.0, float("inf"), float("-inf"), float("nan"), 1e-320):
        rows[-1] = (value, 1.0)
        assert struct.pack("d", mean(rows)) == struct.pack("d", (0.0 + value) / 200)


def test_default_does_not_install_record_loop():
    with epona.install(enable_zig_jit=False) as runtime:
        for _ in range(6):
            bill([Item(2.0, 3)] * 200)
        assert all("kernel:core.record_loop" not in row["optimizations"]
                   for row in runtime.stats()["tier3"]["functions"])


def spread(values):
    center = sum(values) / len(values)
    squares = 0.0
    for value in values:
        d = value - center
        squares += d * d
    return squares / len(values)


def cutoff(records):
    total = 0.0
    for r in records:
        if r["note"] is None:
            continue
        if r["end"]:
            break
        total += r["price"]
    return total


def test_optional_field_and_early_exit(runtime):
    class Note:
        def __bool__(self):
            raise AssertionError("an identity test must not call bool")

    rows = [dict(note=Note(), end=False, price=0.5) for _ in range(200)]
    rows[10]["note"] = None
    rows[22]["end"] = True
    rows[23] = {}
    assert warm(cutoff, rows) == 10.5
    rows[22]["end"] = False
    with pytest.raises(KeyError) as error:
        cutoff(rows)
    assert error.value.args == ("note",)


def test_builtin_and_local_invalidation(runtime, monkeypatch):
    values = [2.0, 5.0] * 100
    assert warm(spread, values) == 2.25
    calls = []
    monkeypatch.setitem(spread.__globals__, "sum", lambda xs: calls.append(xs) or 0.0)
    assert spread(values) == 14.5
    assert calls == [values]


def test_reject_forged_program(runtime):
    from epona.native_loader import core, hook

    def attach(program):
        return hook._record_loop(core._record_step(), {}, 1, ("x",), (0,)*32,
                                 program, 1, 8, None, None, None)

    for op in ((9, 8, 1, 0), (0, 32, 1, 0), (1, 8, 32, 0), (2, 8, 1, 32),
               (4, 0, 0, 0), (5, 2, 0, 0), (6, 0, 0, 0)):
        assert attach(bytes(op)) is None

def test_gc_callback_forces_replay(runtime):
    rows = [Item(2.0, 3)] * 200
    assert warm(total, rows) == 1200
    before = hits(total)
    gc.callbacks.append(lambda phase, info: None)
    assert total(rows) == 1200
    assert hits(total) == before


def test_mixed_layouts_and_receiver_lifetime(runtime):
    import weakref

    class Local(Item):
        pass

    ref = weakref.ref(Local)
    rows = [Local(1.5, 2), Item(2.0, 1), Slot(3.0, 1)] * 100
    assert warm(total, rows) == 800
    del rows, Local
    gc.collect()
    assert ref() is None
    before = hits(total)
    assert total([Slot(2.0, 1)] * 200) == 400
    assert hits(total) > before


def test_recover_after_many_unsupported_receivers(runtime):
    class Custom:
        @property
        def amount(self):
            return 3.0

        enabled = True
        units = 2

    for _ in range(150):
        assert total([Custom()] * 200) == 1200
    before = hits(total)
    for _ in range(70):
        assert total([Slot(2.0, 1)] * 200) == 400
    assert hits(total) > before
