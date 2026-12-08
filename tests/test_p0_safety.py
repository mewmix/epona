"""P0 semantic and memory safety regression tests (AGENTS.md Section 2)."""

from __future__ import annotations

import math

import pytest

import zigaccel
from zigaccel.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, hook

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_p0_2_1_mixed_int_float_comparisons_exact():
    def cmp_if(a, b):
        return (a < b, a <= b, a == b, a != b, a > b, a >= b)

    def cmp_fi(a, b):
        return (a < b, a <= b, a == b, a != b, a > b, a >= b)

    int_vals = [
        -(1 << 63),
        -(1 << 63) + 1,
        -(1 << 53) - 1,
        -(1 << 53),
        -(1 << 53) + 1,
        -2,
        -1,
        0,
        1,
        2,
        (1 << 53) - 1,
        (1 << 53),
        (1 << 53) + 1,
        (1 << 63) - 1025,
        (1 << 63) - 1024,
        (1 << 63) - 1,
    ]
    float_vals = [
        float("-inf"),
        -float(1 << 64),
        -float(1 << 63),
        float(-(1 << 53)),
        -1.5,
        -1.0,
        -0.5,
        -0.0,
        0.0,
        0.5,
        1.0,
        1.5,
        float(1 << 53),
        float((1 << 63) - 1024),
        float(1 << 63),
        float(1 << 64),
        float("inf"),
        float("nan"),
    ]

    ref_if = {(iv, fv): cmp_if(iv, fv) for iv in int_vals for fv in float_vals}
    ref_fi = {(fv, iv): cmp_fi(fv, iv) for fv in float_vals for iv in int_vals}

    with zigaccel.install(hot_threshold=1, loop_threshold=1):
        # Warm with simple values so both signatures compile natively
        assert cmp_if(1, 1.5) == ref_if[(1, 1.5)]
        assert cmp_fi(1.5, 1) == ref_fi[(1.5, 1)]
        for iv in int_vals:
            for fv in float_vals:
                got_if = cmp_if(iv, fv)
                assert got_if == ref_if[(iv, fv)], f"int OP float mismatch for {iv!r}, {fv!r}: {got_if} != {ref_if[(iv, fv)]}"
                got_fi = cmp_fi(fv, iv)
                assert got_fi == ref_fi[(fv, iv)], f"float OP int mismatch for {fv!r}, {iv!r}: {got_fi} != {ref_fi[(fv, iv)]}"
        assert hook.code_stats(cmp_if.__code__)["hits"] >= len(int_vals) * len(float_vals)
        assert hook.code_stats(cmp_fi.__code__)["hits"] >= len(int_vals) * len(float_vals)


def test_p0_2_1_mixed_min_max_exact_type_and_value():
    def my_min(a, b):
        return min(a, b)

    def my_max(a, b):
        return max(a, b)

    cases = [
        (9007199254740993, 9007199254740992.0),
        (9007199254740992, 9007199254740992.0),
        (9007199254740992.0, 9007199254740992),
        (9223372036854775807, float(2**63)),
    ]
    refs_min = [(my_min(a, b), type(my_min(a, b))) for a, b in cases]
    refs_max = [(my_max(a, b), type(my_max(a, b))) for a, b in cases]

    with zigaccel.install(hot_threshold=1, loop_threshold=1):
        for (a, b), (rv, rt) in zip(cases, refs_min):
            gv = my_min(a, b)
            assert gv == rv and type(gv) is rt
        for (a, b), (rv, rt) in zip(cases, refs_max):
            gv = my_max(a, b)
            assert gv == rv and type(gv) is rt
