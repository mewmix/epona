"""Phase 2 & 3 semantic qualification tests for integration/mathematical-runtime-frontier:
1. Exact Python `is` object reference preservation (range extrema, prefix extrema, identity filters,
   dict keys, and singleton group-by values).
2. First/last tie selection matching exact `<`/`<=`/`>`/`>=` comparison semantics.
3. Genuine constructor identity checks for SymPy MPZ (rejecting spoofed __name__/__module__).
4. Multi-threaded concurrent NTT TwiddleCache safety & exact CRT extremes.
5. Tiny-scan and bigint-overflow regression controls + partial execution disabled by default.
"""

from __future__ import annotations

import gc
import sys
import threading
import pytest

import epona
from epona.config import AccelConfig
from epona.native_loader import GUARD_FALLBACK, core, hook


def _fresh_int(n: int) -> int:
    """Create a guaranteed-distinct PyLong object outside CPython's small-int cache."""
    # int(str) for |n| > 256 allocates a fresh heap PyLongObject
    return int(str(n))


def test_partial_execution_disabled_by_default():
    assert AccelConfig().enable_partial_execution is False


def test_prefix_extrema_reference_and_first_last_tie_preservation():
    a1, a2, a3 = _fresh_int(50000), _fresh_int(50000), _fresh_int(50000)
    b1, b2 = _fresh_int(10000), _fresh_int(10000)
    assert a1 is not a2 and a2 is not a3 and b1 is not b2

    xs = [_fresh_int(20000 + i) for i in range(40)]
    xs[5] = a1
    xs[15] = a2
    xs[25] = a3
    xs[3] = b1
    xs[20] = b2

    def pmax_first(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x > acc:
                acc = x
            out.append(acc)
        return out

    def pmax_last(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x >= acc:
                acc = x
            out.append(acc)
        return out

    def pmin_first(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x < acc:
                acc = x
            out.append(acc)
        return out

    def pmin_last(seq):
        out = []
        acc = seq[0]
        for x in seq:
            if x <= acc:
                acc = x
            out.append(acc)
        return out

    ref_max_f = pmax_first(xs)
    ref_max_l = pmax_last(xs)
    ref_min_f = pmin_first(xs)
    ref_min_l = pmin_last(xs)

    # Confirm reference tie semantics differ as expected
    assert ref_max_f[25] is a1 and ref_max_l[25] is a3
    assert ref_min_f[20] is b1 and ref_min_l[20] is b2

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(4):
            got_max_f = pmax_first(xs)
            got_max_l = pmax_last(xs)
            got_min_f = pmin_first(xs)
            got_min_l = pmin_last(xs)
            assert all(g is r for g, r in zip(got_max_f, ref_max_f))
            assert all(g is r for g, r in zip(got_max_l, ref_max_l))
            assert all(g is r for g, r in zip(got_min_f, ref_min_f))
            assert all(g is r for g, r in zip(got_min_l, ref_min_l))
        for fn in (pmax_first, pmax_last, pmin_first, pmin_last):
            assert hook.code_stats(fn.__code__)["hits"] >= 2


def test_range_extrema_reference_and_first_tie_preservation():
    lo1, lo2 = _fresh_int(-99999), _fresh_int(-99999)
    hi1, hi2 = _fresh_int(99999), _fresh_int(99999)
    assert lo1 is not lo2 and hi1 is not hi2

    xs = [_fresh_int(1000 + i) for i in range(64)]
    xs[10] = lo1
    xs[40] = lo2
    xs[12] = hi1
    xs[45] = hi2
    qs = [(0, 64), (10, 64), (11, 64), (0, 20), (13, 64), (12, 46), (40, 46)] * 4

    def rmins(arr, queries):
        return [min(arr[lo:hi]) for lo, hi in queries]

    def rmaxs(arr, queries):
        return [max(arr[lo:hi]) for lo, hi in queries]

    ref_min = rmins(xs, qs)
    ref_max = rmaxs(xs, qs)
    assert ref_min[0] is lo1 and ref_min[2] is lo2
    assert ref_max[0] is hi1 and ref_max[4] is hi2

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(4):
            got_min = rmins(xs, qs)
            got_max = rmaxs(xs, qs)
            assert all(g is r for g, r in zip(got_min, ref_min))
            assert all(g is r for g, r in zip(got_max, ref_max))
        assert hook.code_stats(rmins.__code__)["hits"] >= 2
        assert hook.code_stats(rmaxs.__code__)["hits"] >= 2


def test_identity_filter_preserves_references_while_arithmetic_boxes():
    xs = [_fresh_int(10000 + i) for i in range(64)]

    def filt_id(seq):
        return [x for x in seq if x > 10020]

    def filt_arith(seq):
        return [1 * x + 0 for x in seq if x > 10020]

    ref_id = filt_id(xs)
    ref_ar = filt_arith(xs)
    assert all(r is orig for r, orig in zip(ref_id, xs[21:]))
    assert all(r is not orig for r, orig in zip(ref_ar, xs[21:]))

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(4):
            got_id = filt_id(xs)
            got_ar = filt_arith(xs)
            assert all(g is r for g, r in zip(got_id, ref_id))
            assert got_ar == ref_ar
            assert all(g is not orig for g, orig in zip(got_ar, xs[21:]))
        assert hook.code_stats(filt_id.__code__)["hits"] >= 2
        assert hook.code_stats(filt_arith.__code__)["hits"] >= 2


def test_groupby_key_identity_and_singleton_value_audit():
    k1a, k1b = _fresh_int(70001), _fresh_int(70001)
    k2 = _fresh_int(70002)
    v1a, v1b = _fresh_int(80001), _fresh_int(80002)
    v2 = _fresh_int(90001)
    assert k1a is not k1b

    rows = [(k1a, v1a), (k2, v2), (k1b, v1b)] + [(_fresh_int(60000 + i), _fresh_int(50000 + i)) for i in range(40)]
    keys_only = [k1a, k2, k1b] + [_fresh_int(60000 + i) for i in range(40)]

    def gb_get(pairs):
        out = {}
        for k, v in pairs:
            out[k] = out.get(k, 0) + v
        return out

    def gb_ifelse(pairs):
        out = {}
        for k, v in pairs:
            if k in out:
                out[k] += v
            else:
                out[k] = v
        return out

    def gb_count(seq):
        out = {}
        for k in seq:
            out[k] = out.get(k, 0) + 1
        return out

    ref_get = gb_get(rows)
    ref_ie = gb_ifelse(rows)
    ref_cnt = gb_count(keys_only)

    # Audit stock CPython singleton value identity semantics:
    assert ref_ie[k2] is v2           # `out[k] = v` preserves exact object identity!
    assert ref_get[k2] is not v2      # `0 + v` allocates a fresh int outside [-5, 256]!
    assert list(ref_get.keys())[0] is k1a
    assert list(ref_ie.keys())[0] is k1a
    assert list(ref_cnt.keys())[0] is k1a

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(4):
            g_get = gb_get(rows)
            g_ie = gb_ifelse(rows)
            g_cnt = gb_count(keys_only)

            # Exact insertion order + exact key `is` identity on all 3 forms
            assert all(gk is rk for gk, rk in zip(g_get.keys(), ref_get.keys()))
            assert all(gk is rk for gk, rk in zip(g_ie.keys(), ref_ie.keys()))
            assert all(gk is rk for gk, rk in zip(g_cnt.keys(), ref_cnt.keys()))
            assert g_get == ref_get and g_ie == ref_ie and g_cnt == ref_cnt

            # Exact singleton value identity audit:
            assert g_ie[k2] is v2
            assert g_get[k2] is not v2

        for fn in (gb_get, gb_ifelse, gb_count):
            assert hook.code_stats(fn.__code__)["hits"] >= 2


def test_sympy_mpz_spoofed_constructor_is_rejected():
    """A spoofed class with __name__='mpz' and __module__='gmpy2' must NEVER fool convolution_int recognition."""
    from epona.tier3.convolution import _SYMPY_CONVOLUTION_INT_BODY, _is_genuine_mpz_ctor

    calls = []

    class FakeMpz(int):
        def __new__(cls, v=0):
            calls.append(v)
            return int.__new__(cls, v)

    FakeMpz.__name__ = "mpz"
    FakeMpz.__qualname__ = "mpz"
    FakeMpz.__module__ = "gmpy2"

    assert _is_genuine_mpz_ctor(int) is True
    assert _is_genuine_mpz_ctor(FakeMpz) is False

    ns = {"MPZ": FakeMpz}
    exec(f"def convolution_int(a, b):\n{_SYMPY_CONVOLUTION_INT_BODY}", ns)
    fn = ns["convolution_int"]

    a = [1, 2, 3, 4] * 16
    b = [5, 6, 7, 8] * 16
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        for _ in range(4):
            res = fn(a, b)
            assert len(res) == len(a) + len(b) - 1
        assert len(calls) > 0
        assert hook.code_stats(fn.__code__)["hits"] == 0


def test_ntt_concurrent_threads_and_extremes():
    """Concurrent multi-threaded calls across growing NTT sizes + i64::MIN extremes."""
    errors = []

    def worker(tid: int):
        try:
            for sz in (64, 512, 4096, 8192):
                a = [(tid + i * 17) % 1000 - 500 for i in range(sz)]
                b = [(tid + i * 31) % 1000 - 500 for i in range(sz)]
                res = core._convolve_exact(a, b, 0, -1, 4, 5, 0)
                assert res is not GUARD_FALLBACK
                assert len(res) == 2 * sz - 1
                assert res[0] == a[0] * b[0]
                assert res[-1] == a[-1] * b[-1]
        except Exception as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(t,)) for t in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors

    # Extreme signed i64::MIN values (exact 6-prime CRT in i256)
    imin = -(1 << 63)
    imax = (1 << 63) - 1
    a_ext = [imin] * 40
    b_ext = [imin if i % 2 == 0 else imax for i in range(40)]
    got = core._convolve_exact(a_ext, b_ext, 0, -1, 4, 5, 0)
    assert got is not GUARD_FALLBACK
    exp = [0] * (len(a_ext) + len(b_ext) - 1)
    for i, x in enumerate(a_ext):
        for j, y in enumerate(b_ext):
            exp[i + j] += x * y
    assert got == exp


def test_tiny_scan_and_bigint_overflow_backoff_in_production_mode():
    def prefix_sum(seq):
        out = []
        acc = 0
        for x in seq:
            acc += x
            out.append(acc)
        return out

    def prod_all_small(seq):
        acc = 1
        for x in seq:
            acc *= x
        return acc

    def prod_all_large(seq):
        acc = 1
        for x in seq:
            acc *= x
        return acc

    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False):
        hook.reset_stats()
        xs = list(range(16))
        for _ in range(100):
            assert prefix_sum(xs) == [i * (i + 1) // 2 for i in range(16)]
        assert hook.code_stats(prefix_sum.__code__)["hits"] == 0

        big_small = [10**6] * 10
        for _ in range(100):
            assert prod_all_small(big_small) == 10**60
        assert hook.code_stats(prod_all_small.__code__)["hits"] == 0

        # Large overflowing list (>= 32 elems) attaches monoid_prod then backs off cleanly after 16 value deopts
        big_large = [10**6] * 40
        expected_big = 10**240
        for _ in range(40):
            assert prod_all_large(big_large) == expected_big
        st_big = hook.code_stats(prod_all_large.__code__)
        assert st_big["hits"] == 0
        assert st_big["state"] == 2  # STATE_BLACKLISTED after 16 zero-hit value deopts


def test_uneven_tree_negative_slices_overflow_and_shadowing():
    ns = {}
    exec("def minima(xs, qs):\n    return [min(xs[lo:hi]) for lo, hi in qs]", ns)
    fn = ns["minima"]
    xs = [_fresh_int(10000 + i % 7) for i in range(129)]
    queries = [(-129, -1), (-200, 140), (1, 121), (6, 129), (-19, -2)] * 16
    expected = fn(xs, queries)
    with epona.install(enable_zig_jit=False, hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            got = fn(xs, queries)
            assert len(got) == len(expected) and all(a is b for a, b in zip(got, expected))
        assert hook.code_stats(fn.__code__)["hits"] >= 2
        with pytest.raises(ValueError):
            fn(xs, queries + [(8, -128)])
        ns["min"] = max
        assert fn(xs, queries) == [max(xs[a:b]) for a, b in queries]
        fn.__code__ = (lambda x, q: 42).__code__
        assert fn(xs, queries) == 42


def test_scan_readmission_and_profitable_polymorphism():
    def prefix(xs):
        out = []
        acc = 0
        for x in xs:
            acc += x
            out.append(acc)
        return out

    def product(xs):
        acc = 1
        for x in xs:
            acc *= x
        return acc

    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False):
        for _ in range(100):
            assert prefix([1, 2]) == [1, 3]
            assert product([10**6] * 40) == 10**240
        for _ in range(80):
            assert prefix([1] * 512) == list(range(1, 513))
            assert product([1] * 512) == 1
        before = hook.code_stats(prefix.__code__)["hits"]
        assert before > 0 and hook.code_stats(product.__code__)["hits"] > 0
        for _ in range(100):
            assert prefix([2**62] * 64)[-1] == 2**68
            assert prefix((0.5, 1.25)) == [0.5, 1.75]
        hits = hook.code_stats(prefix.__code__)["hits"]
        assert prefix([1] * 512)[-1] == 512
        assert hook.code_stats(prefix.__code__)["hits"] == hits + 1


def test_real_mpz_and_replaced_constructor():
    from epona.tier3.convolution import _SYMPY_CONVOLUTION_INT_BODY, _is_genuine_mpz_ctor

    for module, ctor in (("gmpy2", "mpz"), ("flint", "fmpz")):
        try:
            lib = __import__(module)
        except ImportError:
            continue
        assert _is_genuine_mpz_ctor(getattr(lib, ctor))

    ns = {"MPZ": int}
    exec(f"def convolution_int(a, b):\n{_SYMPY_CONVOLUTION_INT_BODY}", ns)
    fn = ns["convolution_int"]
    xs = [1, -2, 3] * 128
    expected = fn(xs, xs)
    seen = []
    with epona.install(enable_zig_jit=False):
        for _ in range(4):
            assert fn(xs, xs) == expected
        assert hook.code_stats(fn.__code__)["hits"] > 0
        ns["MPZ"] = lambda v: seen.append(v) or int(v)
        assert fn(xs, xs) == expected and seen


def test_new_signature_after_unsupported_scan():
    class Unsupported:
        def __iter__(self):
            return iter((1, 2))

    def scan(xs):
        out = []
        acc = 0
        for x in xs:
            acc += x
            out.append(acc)
        return out

    with epona.install(enable_zig_jit=False):
        for _ in range(96):
            assert scan(Unsupported()) == [1, 3]
        for _ in range(8):
            assert scan([1] * 512)[-1] == 512
        assert hook.code_stats(scan.__code__)["hits"] > 0
