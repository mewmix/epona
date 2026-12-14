"""Comprehensive semantic, guard-invalidation, polymorphism, exception, and refcount tests for Object VM."""

from __future__ import annotations

import gc
import math
import sys
import weakref
import pytest

import epona
from epona.native_loader import hook

pytestmark = pytest.mark.skipif(
    sys.version_info[:2] != (3, 12) or not hasattr(hook, "_make_object_vm"),
    reason="Object VM requires CPython 3.12 with _make_object_vm",
)


def _install_ovm():
    epona.uninstall()
    epona.install(
        enable_zig_jit=False,
        enable_object_vm=True,
        enable_record_loops=True,
        enable_guarded_objects=True,
        hot_threshold=2,
        loop_threshold=2,
    )
    hook.reset_stats()


def teardown_function():
    epona.uninstall()


def test_slotted_and_dict_attr_mutation_and_math():
    class Point:
        __slots__ = ("x", "y", "z")

        def __init__(self, i):
            self.x = math.sin(i)
            self.y = math.cos(i) * 3.0
            self.z = (self.x * self.x) / 2.0

        def normalize(self):
            norm = math.sqrt(self.x * self.x + self.y * self.y + self.z * self.z)
            self.x /= norm
            self.y /= norm
            self.z /= norm

        def maximize(self, other):
            self.x = self.x if self.x > other.x else other.x
            self.y = self.y if self.y > other.y else other.y
            self.z = self.z if self.z > other.z else other.z
            return self

    def run(n):
        pts = [Point(i) for i in range(n)]
        for p in pts:
            p.normalize()
        cur = pts[0]
        for p in pts[1:]:
            cur = cur.maximize(p)
        return (cur.x, cur.y, cur.z)

    expected = run(50)
    _install_ovm()
    # Warmup + trigger compilation
    for _ in range(3):
        got = run(50)
    assert got == expected
    assert hook.get_stats()["native_hits"] > 0
    assert hook.get_stats()["guard_fails"] == 0


def test_polymorphic_dispatch_and_inline_guard_invalidation():
    class Base:
        def __init__(self, v):
            self.v = v

        def get_v(self):
            return self.v

        def compute(self):
            return self.get_v() * 2

    class SubA(Base):
        pass

    class SubB(Base):
        def get_v(self):
            return self.v + 10

    class SubC(Base):
        def compute(self):
            return self.v * 100

    def total(items):
        acc = 0
        for x in items:
            acc += x.compute()
        return acc

    items_a = [SubA(i) for i in range(10)]
    items_mix = [SubA(1), SubB(2), SubC(3), Base(4), SubA(5), SubB(6)]
    exp_a = total(items_a)
    exp_mix = total(items_mix)

    _install_ovm()
    # Compile on monomorphic SubA list first (inlines SubA.compute & Base.get_v)
    for _ in range(4):
        assert total(items_a) == exp_a
    # Now pass polymorphic mix including overriding SubB and SubC
    assert total(items_mix) == exp_mix

    # Now shadow method on a single instance!
    shadowed = SubA(7)
    shadowed.compute = lambda: 999
    assert total([SubA(1), shadowed, SubA(2)]) == 2 + 999 + 4

    # Now monkey-patch Base.get_v on the class!
    orig_get_v = Base.get_v
    Base.get_v = lambda self: self.v + 100
    try:
        assert total([SubA(1), SubA(2)]) == (101 * 2) + (102 * 2)
    finally:
        Base.get_v = orig_get_v


def test_class_constant_and_global_mutation():
    class Dir:
        FORWARD = 1
        BACKWARD = 2

    class Node:
        def __init__(self, d, a, b):
            self.d = d
            self.a = a
            self.b = b

        def pick(self):
            if self.d == Dir.FORWARD:
                return self.a
            return self.b

    n1 = Node(1, 10, 20)
    n2 = Node(2, 10, 20)

    _install_ovm()
    for _ in range(5):
        assert n1.pick() == 10
        assert n2.pick() == 20

    # Mutate class constant Dir.FORWARD!
    Dir.FORWARD = 2
    assert n1.pick() == 20
    assert n2.pick() == 10
    Dir.FORWARD = 1
    assert n1.pick() == 10


def test_staticmethod_classmethod_and_list_subclass():
    class Coll(list):
        pass

    class Helper:
        @staticmethod
        def add(a, b):
            return a + b

        @classmethod
        def tag(cls, x):
            return x * 3

    def work(n, Coll_cls, Helper_cls):
        c = Coll_cls()
        for i in range(n):
            c.append(Helper_cls.add(i, Helper_cls.tag(i)))
        s = 0
        while len(c):
            s += c.pop(0)
        return s

    expected = work(20, Coll, Helper)
    _install_ovm()
    for _ in range(4):
        assert work(20, Coll, Helper) == expected
    assert hook.code_stats(work.__code__)["hits"] > 0
    assert hook.get_stats()["native_hits"] > 0

    # Instance shadowing on list subclass
    c = Coll([1, 2])
    c.append = lambda x: None
    def call_app(lst, val):
        lst.append(val)
        return len(lst)
    for _ in range(3):
        assert call_app(Coll(), 5) == 1
    assert call_app(c, 99) == 2


def test_exceptions_preserve_mutations_and_order():
    class Box:
        def __init__(self, x):
            self.x = x

        def step(self, denom):
            self.x += 1
            return 10 / denom

    _install_ovm()
    b = Box(0)
    for _ in range(4):
        assert b.step(2) == 5.0
    assert b.x == 4

    with pytest.raises(ZeroDivisionError):
        b.step(0)
    # Mutation before exception MUST be preserved and NOT replayed!
    assert b.x == 5


def test_descriptor_and_property_safety():
    class Checked:
        def __init__(self, v):
            self._v = v
            self.writes = 0

        @property
        def v(self):
            return self._v * 10

        @v.setter
        def v(self, val):
            self.writes += 1
            self._v = val

    def bump(obj, delta):
        cur = obj.v
        obj.v = cur + delta
        return obj.v

    c_stock = Checked(2)
    exp = (bump(c_stock, 3), c_stock.writes)

    _install_ovm()
    c_ovm = Checked(2)
    for _ in range(3):
        tmp = Checked(1)
        bump(tmp, 1)
    got = (bump(c_ovm, 3), c_ovm.writes)
    assert got == exp


def test_materialized_dict_and_no_object_leaks():
    class Item:
        def __init__(self, x):
            self.x = x

        def inc(self):
            self.x += 1
            return self.x

    _install_ovm()
    item = Item(10)
    wr = weakref.ref(item)
    for _ in range(5):
        item.inc()
    assert item.x == 15
    # Force __dict__ materialization mid-flight
    d = item.__dict__
    assert d["x"] == 15
    assert item.inc() == 16
    assert d["x"] == 16

    del d
    del item
    gc.collect()
    assert wr() is None


def test_uninstall_reentrantly_during_execution():
    class Trigger:
        def __init__(self):
            self.ran = 0

        def kill(self, do_kill):
            if do_kill:
                epona.uninstall()
            self.ran += 1

        def run(self, do_kill):
            self.kill(do_kill)
            self.ran += 10
            return self.ran

    _install_ovm()
    t = Trigger()
    for _ in range(4):
        t.ran = 0
        assert t.run(False) == 11
    assert hook.get_stats()["native_hits"] > 0
    # Now trigger epona.uninstall() reentrantly inside a compiled Object VM method!
    t.ran = 0
    assert t.run(True) == 11
    assert t.ran == 11


def test_sole_owner_float_reuse_does_not_alias_escaped_refs():
    class Acc:
        __slots__ = ("val",)

        def __init__(self, x):
            self.val = float(x)

        def step(self):
            self.val = self.val + 1.5
            return self.val

    _install_ovm()
    a = Acc(1.0)
    for _ in range(4):
        a.step()
    # Keep a reference to the current float object!
    saved = a.val
    assert saved == 7.0
    a.step()
    # saved MUST remain 7.0 (refcnt > 1 prevents in-place overwrite!)
    assert saved == 7.0
    assert a.val == 8.5
