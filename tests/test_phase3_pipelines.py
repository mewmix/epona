"""Comprehensive semantic parity and edge-case tests for Phase 3 pipelines:
- 3a: Fused generator-chain sum pipelines (record_loop)
- 3b: Guarded PEP 709 record dict/list comprehensions (record_proj)
- 3c: Guarded csv.DictReader.__next__ C fast path
- 3d: Exact dyadic u256 statistics._ss kernel
"""

from __future__ import annotations

import csv
import dataclasses
import decimal
import fractions
import gc
import io
import math
import random
import statistics
import sys

import pytest

import epona
from epona.native_loader import HOOK_AVAILABLE, hook


@pytest.fixture(autouse=True)
def _isolate_gc_callbacks():
    saved = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = saved


def _install_p3():
    epona.uninstall()
    epona.install(
        enable_library_pipelines=True,
        enable_zig_jit=False,
        enable_record_loops=True,
        enable_object_vm=True,
        enable_guarded_objects=True,
        hot_threshold=2,
        loop_threshold=2,
    )
    if HOOK_AVAILABLE:
        hook.reset_stats()


def teardown_function():
    epona.uninstall()


# ---------------------------------------------------------------------------
# 3a: Generator-chain fusion (CPython 3.12)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.version_info[:2] != (3, 12) or not HOOK_AVAILABLE, reason="Requires CPython 3.12 hook")
def test_generator_chain_sum_fusion_parity_and_guards():
    def stream_two_stage(entries):
        approved = (r for r in entries if r["approved"])
        return sum(r["hours"] for r in approved if r["manager"] is None)

    def stream_one_stage(entries):
        return sum(r["hours"] * 2 for r in entries if r["approved"])

    @dataclasses.dataclass
    class Rec:
        active: bool
        owner: str | None
        qty: int

    def stream_objects(items):
        live = (x for x in items if x.active)
        return sum(x.qty for x in live if x.owner is not None)

    rng = random.Random(7)
    rows = [
        dict(
            hours=rng.randrange(0, 50),
            manager=None if i % 5 == 0 else "Lee",
            approved=i % 3 != 0,
        )
        for i in range(300)
    ]
    objs = [Rec(i % 2 == 0, None if i % 4 == 0 else "A", i % 10) for i in range(300)]

    exp2 = stream_two_stage(rows)
    exp1 = stream_one_stage(rows)
    exp_obj = stream_objects(objs)

    _install_p3()
    for _ in range(4):
        assert stream_two_stage(rows) == exp2
        assert stream_one_stage(rows) == exp1
        assert stream_objects(objs) == exp_obj

    assert hook.code_stats(stream_two_stage.__code__)["hits"] > 0
    assert hook.code_stats(stream_one_stage.__code__)["hits"] > 0
    assert hook.code_stats(stream_objects.__code__)["hits"] > 0

    # Lazy short-circuiting: unapproved row missing "hours" must NOT raise KeyError!
    lazy_rows = list(rows) + [{"approved": False, "manager": None}]
    assert stream_two_stage(lazy_rows) == exp2

    # Big-int overflow falls back cleanly to Python exact bignum sum
    big_rows = [{"approved": True, "manager": None, "hours": 1 << 62} for _ in range(200)]
    assert stream_two_stage(big_rows) == 200 * (1 << 62)

    # Float values fall back cleanly to CPython compensated sum
    float_rows = [{"approved": True, "manager": None, "hours": 0.1} for _ in range(200)]
    epona.uninstall()
    exp_f = stream_two_stage(float_rows)
    _install_p3()
    for _ in range(3):
        assert stream_two_stage(float_rows) == exp_f


# ---------------------------------------------------------------------------
# 3b: Guarded PEP 709 record comprehensions (CPython 3.12)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.version_info[:2] != (3, 12) or not HOOK_AVAILABLE, reason="Requires CPython 3.12 hook")
def test_record_dict_and_list_comprehension_parity_and_unicode():
    def transform_dict(entries):
        return {
            r["name"].upper(): round(r["rate"] * r["hours"], 2)
            for r in entries
            if r["approved"] and r["manager"] is not None
        }

    def transform_list(entries):
        return [r["name"].strip().lower() for r in entries if r["approved"]]

    rng = random.Random(13)
    rows = [
        dict(
            name=f"Employee {i}" if i % 25 != 0 else f"Straße {i}",
            hours=rng.randrange(1, 40),
            rate=rng.random() * 80.0,
            manager=None if i % 7 == 0 else "Lee",
            approved=i % 3 != 0,
        )
        for i in range(300)
    ]
    # Add classic IEEE/dtoa halfway rounding edge case (2.675 * 1 -> 2.67)
    rows.append(dict(name="halfway", hours=1, rate=2.675, manager="Lee", approved=True))
    # Add key collision (later overwrites earlier)
    rows.append(dict(name="Employee 1", hours=10, rate=9.99, manager="Lee", approved=True))

    exp_d = transform_dict(rows)
    exp_l = transform_list(rows)

    _install_p3()
    for _ in range(4):
        got_d = transform_dict(rows)
        got_l = transform_list(rows)
        assert got_d == exp_d
        assert list(got_d.keys()) == list(exp_d.keys())
        assert got_l == exp_l

    assert hook.code_stats(transform_dict.__code__)["hits"] > 0
    assert got_d["HALFWAY"] == round(2.675, 2)
    assert "STRASSE 25" in got_d

    # Empty input & missing key exception parity
    assert transform_dict([]) == {}
    bad_rows = list(rows) + [dict(approved=True, manager="Lee")]
    with pytest.raises(KeyError):
        transform_dict(bad_rows)


# ---------------------------------------------------------------------------
# 3c: Guarded csv.DictReader.__next__ (CPython 3.12)
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.version_info[:2] != (3, 12) or not HOOK_AVAILABLE, reason="Requires CPython 3.12 hook")
def test_csv_dictreader_fast_path_parity_and_edge_cases():
    raw = (
        "a,b,c\n"
        "1,2,3\n"
        "\n"
        "4,5\n"
        "6,7,8,9,10\n"
        "\n\n"
        "11,12,13\n"
    )

    def read_all(text, **kw):
        dr = csv.DictReader(io.StringIO(text), **kw)
        assert iter(dr) is dr
        out = []
        for row in dr:
            out.append((dr.line_num, row))
        return out

    exp_default = read_all(raw)
    exp_rest = read_all(raw, restkey="EXTRA", restval="MISSING")
    exp_explicit = read_all("1,2,3\n4,5,6\n", fieldnames=["x", "y", "z"])

    _install_p3()
    got_default = read_all(raw)
    got_rest = read_all(raw, restkey="EXTRA", restval="MISSING")
    got_explicit = read_all("1,2,3\n4,5,6\n", fieldnames=["x", "y", "z"])

    assert got_default == exp_default
    assert got_rest == exp_rest
    assert got_explicit == exp_explicit

    hits, fallbacks = hook._csv_dictreader_stats()
    assert hits >= 7

    # Subclass must fall back cleanly
    class MyReader(csv.DictReader):
        def __next__(self):
            row = super().__next__()
            row["sub"] = True
            return row

    sub_rows = list(MyReader(io.StringIO("k,v\n1,2\n3,4\n")))
    assert sub_rows == [{"k": "1", "v": "2", "sub": True}, {"k": "3", "v": "4", "sub": True}]


# ---------------------------------------------------------------------------
# 3d: Exact dyadic u256 statistics._ss (ABI3, all CPython 3.11-3.15)
# ---------------------------------------------------------------------------


def test_exact_statistics_ss_bit_exact_parity_and_fallbacks():
    rng = random.Random(3024)
    gauss_vals = [rng.gauss(7.0, 3.0) for _ in range(2000)]
    tiny_vals = [1e-12 + i * 1e-15 for i in range(500)]
    neg_vals = [-100.5, -20.25, -0.125, 0.0, 42.75]
    zeros = [0.0, -0.0, 0.0, 0.0]
    wide_vals = [1e-30, 1e30, 1.0]
    nan_vals = [1.0, float("nan"), 2.0]
    dec_vals = [decimal.Decimal("1.5"), decimal.Decimal("2.5"), decimal.Decimal("3.5")]
    frac_vals = [fractions.Fraction(1, 3), fractions.Fraction(2, 3), fractions.Fraction(4, 3)]

    epona.uninstall()
    expected = {}
    for label, seq in (
        ("gauss", gauss_vals),
        ("tuple", tuple(gauss_vals[:200])),
        ("tiny", tiny_vals),
        ("neg", neg_vals),
        ("zeros", zeros),
        ("wide", wide_vals),
        ("dec", dec_vals),
        ("frac", frac_vals),
    ):
        expected[label] = (
            statistics.stdev(seq),
            statistics.variance(seq),
            statistics.pstdev(seq),
            statistics.pvariance(seq),
        )

    _install_p3()
    for label, seq in (
        ("gauss", gauss_vals),
        ("tuple", tuple(gauss_vals[:200])),
        ("tiny", tiny_vals),
        ("neg", neg_vals),
        ("zeros", zeros),
        ("wide", wide_vals),
        ("dec", dec_vals),
        ("frac", frac_vals),
    ):
        got = (
            statistics.stdev(seq),
            statistics.variance(seq),
            statistics.pstdev(seq),
            statistics.pvariance(seq),
        )
        assert got == expected[label], f"Mismatch on {label}: {got} != {expected[label]}"

    assert math.isnan(statistics.variance(nan_vals))
    with pytest.raises(statistics.StatisticsError):
        statistics.stdev([1.0])
    with pytest.raises(statistics.StatisticsError):
        statistics.pvariance([])

    st = epona.stats()
    assert st["tier1"]["by_kernel_hits"].get("statistics._ss", 0) >= 16


# ---------------------------------------------------------------------------
# 3e: Object VM closures (LOAD_DEREF) + bool() + iter_unpack
# ---------------------------------------------------------------------------


@pytest.mark.skipif(sys.version_info[:2] != (3, 12) or not HOOK_AVAILABLE, reason="Requires CPython 3.12 hook")
def test_object_vm_closure_and_struct_unpack_pipeline():
    import struct

    p = struct.Struct("<IhHf")
    raw = b"".join(p.pack(i, i % 100 - 50, i % 256, i / 16.0) for i in range(400))
    threshold = 0

    def scan():
        total = 0.0
        alarms = 0
        for seq, temp, flags, value in p.iter_unpack(raw):
            total += value
            alarms += bool(flags & 1 and temp > threshold)
        return total, alarms

    exp0 = scan()
    _install_p3()
    for _ in range(4):
        assert scan() == exp0
    assert hook.code_stats(scan.__code__)["hits"] > 0

    # Live closure cell mutation must be observed without guard failures!
    threshold = 20
    epona.uninstall()
    exp1 = scan()
    _install_p3()
    for _ in range(4):
        assert scan() == exp1
    threshold = -10
    assert scan()[1] > exp1[1]


def test_monkey_patches_are_never_adopted_as_stdlib(monkeypatch):
    epona.uninstall()
    original = statistics._ss
    events = []

    def custom(data, c=None):
        events.append("ss")
        return original(data, c)

    monkeypatch.setattr(statistics, "_ss", custom)
    monkeypatch.setattr(csv.DictReader, "__next__", lambda self: "custom")
    monkeypatch.setattr(dataclasses, "asdict", lambda obj: obj)
    with epona.install(enable_library_pipelines=True):
        assert statistics.variance([1., 2., 3.]) == 1 and events == ["ss"]
        assert next(csv.DictReader([])) == "custom"
        assert dataclasses.asdict(42) == 42
    assert statistics._ss is custom


def test_csv_continuation_after_uninstall_and_field_mutation():
    epona.uninstall()
    events = []

    def source():
        yield "a,b\n"
        yield "1,2\n"
        yield "3,4\n"
        events.append("last")
        reader.fieldnames = ["b", "a"]
        epona.uninstall()
        yield "5,6\n"

    with epona.install(enable_library_pipelines=True, enable_zig_jit=False):
        reader = csv.DictReader(source())
        assert next(reader) == {"a": "1", "b": "2"}
        assert next(reader) == {"a": "3", "b": "4"}
        if sys.version_info[:2] == (3, 12):
            assert hook._csv_dictreader_stats()[0] > 0
        assert next(reader) == {"b": "5", "a": "6"}
        assert events == ["last"] and reader.line_num == 4


def test_private_hook_restoration_respects_new_owner():
    epona.uninstall()
    original = statistics._ss
    with epona.install(enable_library_pipelines=True):
        assert statistics._ss.__wrapped__ is original
        statistics._ss = original
    assert statistics._ss is original
