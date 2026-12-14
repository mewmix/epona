"""Tests for the guarded CPython 3.12 dataclass asdict fast path."""

from __future__ import annotations

import collections
import copy
import dataclasses
import gc
import sys
import weakref
from dataclasses import InitVar, asdict, dataclass, field
from typing import ClassVar

import pytest

import epona
from epona.native_loader import HOOK_AVAILABLE, hook


pytestmark = pytest.mark.skipif(
    sys.version_info[:2] != (3, 12) or not HOOK_AVAILABLE,
    reason="Guarded dataclass asdict fast path requires CPython 3.12 eval hook",
)


@dataclass
class _FlatLine:
    sku: str
    units: int
    price: float
    taxable: bool


@dataclass(slots=True)
class _SlottedParcel:
    weight: float
    zone: int
    returned: bool


@dataclass
class _WithDefaults:
    a: int
    b: str = "hello"
    c: tuple[int, ...] = (1, 2)
    cls_var: ClassVar[int] = 99
    init_only: InitVar[int] = 5


@dataclass
class _NestedOrder:
    order_id: str
    lines: list[_FlatLine]
    parcel: _SlottedParcel
    meta: dict[str, object]
    tags: tuple[str, ...]


class _CustomCopy:
    def __init__(self, val: int, log: list[int] | None = None):
        self.val = val
        self.log = log

    def __deepcopy__(self, memo):
        if self.log is not None:
            self.log.append(self.val)
        return _CustomCopy(self.val * 10)

    def __eq__(self, other):
        return isinstance(other, _CustomCopy) and self.val == other.val


def _fresh_install():
    epona.uninstall()
    epona.install(enable_zig_jit=False, enable_library_pipelines=True)


def test_preexisting_import_and_slotted_parity():
    lines = [_FlatLine(f"SKU{i}", i + 1, i * 1.25, i % 2 == 0) for i in range(20)]
    parcels = [_SlottedParcel(i * 0.5, i % 4, i % 3 == 0) for i in range(20)]

    expected_lines = [asdict(x) for x in lines]
    expected_parcels = [dataclasses.asdict(p) for p in parcels]

    _fresh_install()
    try:
        # Both pre-imported `asdict` and module attribute `dataclasses.asdict` hit native path.
        got_lines = [asdict(x) for x in lines]
        got_parcels = [dataclasses.asdict(p) for p in parcels]
        assert got_lines == expected_lines
        assert got_parcels == expected_parcels

        hits, fallbacks = hook._dc_asdict_stats()
        assert hits == 40
        assert fallbacks == 0
    finally:
        epona.uninstall()


def test_nested_containers_namedtuple_defaultdict_and_deepcopy():
    Pt = collections.namedtuple("Pt", ["x", "y"])
    dd = collections.defaultdict(list)
    dd["a"].append(_FlatLine("X", 1, 2.5, True))

    log_stock: list[int] = []
    log_epona: list[int] = []

    def make_order(log: list[int]) -> _NestedOrder:
        return _NestedOrder(
            order_id="ORD-1",
            lines=[_FlatLine("A", 2, 3.5, True), _FlatLine("B", 1, 4.0, False)],
            parcel=_SlottedParcel(1.2, 3, False),
            meta={"pt": Pt(1, _FlatLine("C", 3, 1.0, True)), "dd": dd, "custom": _CustomCopy(7, log)},
            tags=("rush", "fragile"),
        )

    expected = asdict(make_order(log_stock))

    _fresh_install()
    try:
        got = asdict(make_order(log_epona))
        assert got == expected
        assert type(got["meta"]["pt"]) is Pt
        assert type(got["meta"]["dd"]) is collections.defaultdict
        assert got["meta"]["dd"].default_factory is list
        assert log_epona == log_stock == [7]
        hits, _ = hook._dc_asdict_stats()
        assert hits >= 1
    finally:
        epona.uninstall()


def test_custom_dict_factory_and_defaults():
    item = _WithDefaults(10)
    expected_default = asdict(item)
    expected_od = asdict(item, dict_factory=collections.OrderedDict)

    _fresh_install()
    try:
        got_default = asdict(item)
        got_od = asdict(item, dict_factory=collections.OrderedDict)
        assert got_default == expected_default == {"a": 10, "b": "hello", "c": (1, 2)}
        assert got_od == expected_od
        assert type(got_od) is collections.OrderedDict
        assert list(got_od.keys()) == ["a", "b", "c"]
        hits, fallbacks = hook._dc_asdict_stats()
        assert hits == 2
        assert fallbacks == 0
    finally:
        epona.uninstall()


def test_class_mutation_property_descriptor_and_fields_dict_mutation():
    @dataclass
    class Mut:
        x: int
        y: int = 2

    m = Mut(10)
    _fresh_install()
    try:
        assert asdict(m) == {"x": 10, "y": 2}
        # Mutate instance dict so it materializes and adds extra non-field attribute
        m.extra = "ignored"
        assert asdict(m) == {"x": 10, "y": 2}

        # Delete attribute -> AttributeError parity
        del m.x
        with pytest.raises(AttributeError):
            asdict(m)
        m.x = 20

        # Replace field on class with a @property descriptor -> must observe property
        Mut.y = property(lambda self: self.x + 1)  # type: ignore[assignment]
        assert asdict(m) == {"x": 20, "y": 21}

        # Non-dataclass and dataclass class itself raise TypeError
        with pytest.raises(TypeError):
            asdict(123)
        with pytest.raises(TypeError):
            asdict(Mut)

        # In-place __dataclass_fields__ mutation invalidates plan
        @dataclass
        class Dyn:
            a: int
            b: int

        d = Dyn(1, 2)
        assert asdict(d) == {"a": 1, "b": 2}
        f_b = Dyn.__dataclass_fields__.pop("b")
        try:
            assert asdict(d) == {"a": 1}
        finally:
            Dyn.__dataclass_fields__["b"] = f_b
    finally:
        epona.uninstall()


def test_reentrant_uninstall_and_no_class_leak():
    class _UninstallCopy:
        def __deepcopy__(self, memo):
            epona.uninstall()
            return "uninstalled"

    @dataclass
    class Carrier:
        a: int
        b: object

    _fresh_install()
    try:
        res = asdict(Carrier(1, _UninstallCopy()))
        assert res == {"a": 1, "b": "uninstalled"}
    finally:
        epona.uninstall()

    # Dynamic dataclass types must not be leaked by the plan cache.
    _fresh_install()
    try:
        def make_and_run():
            @dataclass
            class Ephemeral:
                v: int

            assert asdict(Ephemeral(42)) == {"v": 42}
            return weakref.ref(Ephemeral)

        ref = make_and_run()
        gc.collect()
        assert ref() is None
    finally:
        epona.uninstall()


def test_deepcopy_can_mutate_a_later_field_without_replay():
    events = []

    class Rebind:
        def __deepcopy__(self, memo):
            events.append("copy")
            record.second = 9
            return "copied"

    @dataclass
    class Record:
        first: object
        second: int

    for factory in (dict, collections.OrderedDict):
        record = Record(Rebind(), 1)
        expected = asdict(record, dict_factory=factory)
        record.second = 1
        events.clear()
        _fresh_install()
        try:
            assert asdict(record, dict_factory=factory) == expected
            assert events == ["copy"]
            assert hook._dc_asdict_stats()[0] == 1
        finally:
            epona.uninstall()
