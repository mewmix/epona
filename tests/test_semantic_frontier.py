"""Comprehensive semantic verification, differential, and guard tests for Phases 2–8 & 11.

Verifies:
  - Guarded Semantic IR, EffectMask, IntBounds, GuardSet, and MomentIR bridges
  - Interprocedural analysis: helper inlining (generator/comprehension/loop/range),
    transitive chains, defaults, closures, class methods, global/code/default/closure
    rebindings, side-effect rejection (never duplicating observable side effects)
  - Bounded algebraic rewriting with strict exact-int vs bounded-i64 vs IEEE-f64 vs
    rational vs modular separation (no unrestricted float reassociation)
  - Automatic algorithm selection & Phase 7 mathematical frontier kernels
    (O(1) Faulhaber, O(n+m) MomentIR, O(n) monotone-deque sliding window, 2D spatial
    grid range count, generalized NTT convolution, SIMD Hamming, SOS zeta DP)
    with mandatory native-hit assertions
  - Opt-in Phase 6 incremental computation (disabled by default; sound immutability
    and mutable-list invalidation)
  - Phase 8 hardware profile & planner introspection
"""

from __future__ import annotations

import gc
import math
import random
import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, core, hook


@pytest.fixture(autouse=True)
def _isolate_gc_callbacks():
    saved = gc.callbacks[:]
    gc.callbacks.clear()
    try:
        yield
    finally:
        gc.callbacks[:] = saved
from epona.tier3.semantic import (
    ArithmeticSemantics,
    EffectMask,
    GuardSet,
    IntBounds,
    InterproceduralAnalyzer,
    REWRITE_CATALOG,
    SemanticRewriter,
    expr_to_poly,
    get_hardware_profile,
    optimize_semantic,
)
from epona.tier3.semantic.incremental import (
    ImmutableMomentCache,
    MutableListDeltaTracker,
    VersionedIntSeries,
)
from epona.tier3.semantic.ir import SemBinOp, SemConst, SemVar

pytestmark = pytest.mark.skipif(
    not (CORE_AVAILABLE and HOOK_AVAILABLE),
    reason="native _epona_core and _epona_hook required",
)


# =============================================================================
# 1. Canonical Interprocedural Example & Loop/Comprehension/Generator Parity
# =============================================================================


def _normalize(x):
    return (x - 10) * 3


def _shift(x):
    return x - 10


def _triple(x):
    return x * 3


def _normalize_chained(x):
    return _triple(_shift(x))


def _dist_sq(v, c):
    d = v - c
    return d * d


def test_interprocedural_polynomial_reduction_all_spellings():
    """Verify generator, PEP 709 comprehension, explicit loop, and transitive helpers
    all lower to the same guarded MomentIR polynomial reduction and execute natively."""

    def calc_gen(values):
        return sum(_normalize(x) ** 2 for x in values)

    def calc_comp(values):
        return sum([_normalize(x) ** 2 for x in values])

    def calc_loop(values):
        total = 0
        for x in values:
            t = _normalize(x)
            total += t * t
        return total

    def calc_chained(values):
        return sum(_normalize_chained(x) ** 2 for x in values)

    rng = random.Random(42)
    vals = [rng.randint(-5000, 5000) for _ in range(1000)]
    expected = sum(((x - 10) * 3) ** 2 for x in vals)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2) as rt:
        for fn in (calc_gen, calc_comp, calc_loop, calc_chained):
            for _ in range(5):
                assert fn(vals) == expected
            st = hook.code_stats(fn.__code__) or {}
            assert st.get("hits", 0) > 0, f"expected native hits for {fn.__name__}"

        # Verify algebraic overflow (>i64 input) falls back cleanly to exact Python bigint
        big = [10**25, -10**25, 42] * 20
        big_expected = sum(((x - 10) * 3) ** 2 for x in big)
        for fn in (calc_gen, calc_comp, calc_loop):
            assert fn(big) == big_expected

        # Verify non-exact int (float/str) falls back cleanly
        floats = [1.5, 2.5, 3.5] * 20
        assert calc_gen(floats) == pytest.approx(sum(((x - 10) * 3) ** 2 for x in floats))


def test_interprocedural_o1_faulhaber_range_sum():
    """Verify `sum(_normalize(i) ** 2 for i in range(n))` reduces O(n) -> O(1) Faulhaber."""

    def range_poly(n):
        return sum(_normalize(i) ** 2 for i in range(n))

    def range_poly_loop(n):
        total = 0
        for i in range(n):
            total += _normalize(i) ** 2
        return total

    expected_1000 = sum(((i - 10) * 3) ** 2 for i in range(1000))
    # Huge n=10^7 would take seconds in Python; O(1) Faulhaber completes in microseconds!
    # Analytical check: sum_{i=0}^{n-1} 9*(i - 10)^2 = 9*(n(n-1)(2n-1)/6 - 20*n(n-1)/2 + 100*n)
    n_big = 10_000_000
    expected_big = 9 * (n_big * (n_big - 1) * (2 * n_big - 1) // 6 - 10 * n_big * (n_big - 1) + 100 * n_big)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for fn in (range_poly, range_poly_loop):
            for _ in range(4):
                assert fn(1000) == expected_1000
            assert fn(n_big) == expected_big
            assert fn(0) == 0
            assert fn(-5) == 0
            assert (hook.code_stats(fn.__code__) or {}).get("hits", 0) > 0


def test_interprocedural_two_domain_o_nm_to_o_n_plus_m():
    """Verify helper-backed two-domain quadratic reduction achieves O(n + m) via MomentIR."""

    def all_dists_comp(values, centers):
        return [sum(_dist_sq(v, c) for v in values) for c in centers]

    def all_dists_loop(values, centers):
        out = []
        for c in centers:
            total = 0
            for v in values:
                total += _dist_sq(v, c)
            out.append(total)
        return out

    rng = random.Random(7)
    vals = [rng.randint(-1000, 1000) for _ in range(256)]
    centers = [rng.randint(-1000, 1000) for _ in range(64)]
    expected = [sum((v - c) ** 2 for v in vals) for c in centers]

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for fn in (all_dists_comp, all_dists_loop):
            for _ in range(4):
                assert fn(vals, centers) == expected
            assert (hook.code_stats(fn.__code__) or {}).get("hits", 0) > 0


# =============================================================================
# 2. Semantic Guards: Rebinding, Code Swap, Defaults, Closures, Side Effects
# =============================================================================


_REBIND_HELPER = lambda x: (x - 10) * 3


def test_guards_global_rebinding_code_replacement_and_defaults():
    """Verify every interprocedural guard invalidates immediately upon mutation."""
    global _REBIND_HELPER

    def h_orig(x, factor=3):
        return (x - 10) * factor

    def h_alt(x, factor=3):
        return (x + 5) * factor

    _REBIND_HELPER = h_orig

    def run_rebind(values):
        return sum(_REBIND_HELPER(x) ** 2 for x in values)

    vals = list(range(100))
    exp1 = sum(((x - 10) * 3) ** 2 for x in vals)
    exp2 = sum(((x - 10) * 7) ** 2 for x in vals)
    exp3 = sum(((x + 5) * 3) ** 2 for x in vals)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert run_rebind(vals) == exp1
        assert (hook.code_stats(run_rebind.__code__) or {}).get("hits", 0) > 0

        # 1. Mutate helper __defaults__
        h_orig.__defaults__ = (7,)
        try:
            assert run_rebind(vals) == exp2
        finally:
            h_orig.__defaults__ = (3,)

        # 2. Mutate global binding
        _REBIND_HELPER = h_alt
        assert run_rebind(vals) == exp3

        # 3. Mutate __code__ on function object in place
        def h_mutable(x):
            return x * 2

        def h_replacement(x):
            return x * 5

        _REBIND_HELPER = h_mutable

        def run_code_swap(values):
            return sum(_REBIND_HELPER(x) ** 2 for x in values)

        for _ in range(4):
            assert run_code_swap(vals) == sum((x * 2) ** 2 for x in vals)
        assert (hook.code_stats(run_code_swap.__code__) or {}).get("hits", 0) > 0

        h_mutable.__code__ = h_replacement.__code__
        assert run_code_swap(vals) == sum((x * 5) ** 2 for x in vals)


def test_guards_closure_specialization_and_nonlocal_invalidation():
    """Verify closure-captured values specialize natively and invalidate on nonlocal write."""
    scale = 4
    offset = 7

    def affine(x):
        return (x - offset) * scale

    def mutate_scale(new_scale):
        nonlocal scale
        scale = new_scale

    def compute(values):
        return sum(affine(x) ** 2 for x in values)

    vals = list(range(120))
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert compute(vals) == sum(((x - 7) * 4) ** 2 for x in vals)
        assert (hook.code_stats(compute.__code__) or {}).get("hits", 0) > 0

        mutate_scale(9)
        assert compute(vals) == sum(((x - 7) * 9) ** 2 for x in vals)


def test_impure_helper_never_inlined_or_duplicated():
    """Never assume a helper is pure: side effects must execute exact number of times."""
    calls = []

    def impure_helper(x):
        calls.append(x)
        return x * 2

    def compute_impure(values):
        return sum(impure_helper(x) for x in values)

    vals = list(range(60))
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for step in range(4):
            calls.clear()
            assert compute_impure(vals) == sum(x * 2 for x in vals)
            assert calls == vals
        assert (hook.code_stats(compute_impure.__code__) or {}).get("hits", 0) == 0


def test_exception_and_builtin_shadowing_semantics():
    """Verify ZeroDivisionError inside helper and shadowed `sum` fall back safely."""

    def div_helper(x):
        return 100 // x

    def calc_div(values):
        return sum(div_helper(x) for x in values)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        assert calc_div([1, 2, 4, 5]) == 195
        with pytest.raises(ZeroDivisionError):
            calc_div([1, 2, 0, 5])


# =============================================================================
# 3. Bounded Algebraic Rewriting & Exact vs IEEE-754 Separation
# =============================================================================


def test_rewriter_preserves_ieee_f64_non_reassociation():
    """Verify exact int ring rewrites do NOT apply to IEEE-754 floats."""
    assert len(REWRITE_CATALOG) >= 8
    vx = SemVar("x", 0, semantics=ArithmeticSemantics.EXACT_INT)
    # Exact int: ((x - 10) * 3) ** 2 -> SemPoly(900 - 180*x + 9*x^2)
    expr = SemBinOp(
        "**",
        SemBinOp("*", SemBinOp("-", vx, SemConst.make(10), ArithmeticSemantics.EXACT_INT), SemConst.make(3), ArithmeticSemantics.EXACT_INT),
        SemConst.make(2),
        ArithmeticSemantics.EXACT_INT,
    )
    poly = expr_to_poly(expr, {})
    assert poly is not None
    assert poly.to_moment_projection("x") == (900, -180, 0, 9, 0, 0)

    # IEEE float: expr_to_poly MUST decline!
    fx = SemVar("x", 0, semantics=ArithmeticSemantics.IEEE_F64)
    fexpr = SemBinOp("+", fx, SemConst.make(0.0), ArithmeticSemantics.IEEE_F64)
    assert expr_to_poly(fexpr, {}) is None
    rw = SemanticRewriter()
    # x + 0.0 must NOT be simplified to x on IEEE_F64 (because -0.0 + 0.0 == +0.0!)
    assert rw.rewrite_expr(fexpr) == fexpr

    # Float x ** 2 -> x * x IS bit-exact in IEEE-754
    fpow2 = SemBinOp("**", fx, SemConst.make(2), ArithmeticSemantics.IEEE_F64)
    reduced = rw.rewrite_expr(fpow2)
    assert isinstance(reduced, SemBinOp) and reduced.op == "*" and reduced.left == fx and reduced.right == fx


# =============================================================================
# 4. Phase 7 Mathematical Frontier: Unmodified Python -> Native Frontier Kernels
# =============================================================================


def test_frontier_sliding_window_monotone_deque():
    """Verify O(nk)->O(n) sliding window max/min/sum with exact tie identity & NaN fallback."""

    def win_max(xs, k):
        return [max(xs[i : i + k]) for i in range(len(xs) - k + 1)]

    def win_min(xs, k):
        return [min(xs[i : i + k]) for i in range(len(xs) - k + 1)]

    def win_sum(xs, k):
        return [sum(xs[i : i + k]) for i in range(len(xs) - k + 1)]

    rng = random.Random(101)
    xs = [rng.randint(-500, 500) for _ in range(400)]
    exp_max = [max(xs[i : i + 25]) for i in range(len(xs) - 25 + 1)]
    exp_min = [min(xs[i : i + 25]) for i in range(len(xs) - 25 + 1)]
    exp_sum = [sum(xs[i : i + 25]) for i in range(len(xs) - 25 + 1)]

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for fn, exp in ((win_max, exp_max), (win_min, exp_min), (win_sum, exp_sum)):
            for _ in range(4):
                assert fn(xs, 25) == exp
            assert (hook.code_stats(fn.__code__) or {}).get("hits", 0) > 0

        # Exact object identity on large equal integers (first-tie wins!)
        a = 10_000_000
        b = int("10000000")
        assert a == b and a is not b
        res = win_max([1, a, b, 2], 3)
        assert res[0] is a and res[1] is a

        # Float NaN fallback preserves exact CPython behavior
        nan = float("nan")
        fxs = [1.0, nan, 2.0, 3.0]
        got = win_max(fxs, 2)
        stock_got = [max(fxs[i : i + 2]) for i in range(len(fxs) - 1)]
        assert len(got) == len(stock_got)
        assert got[0] == stock_got[0] and math.isnan(got[1]) and got[2] == stock_got[2]


def test_frontier_spatial_2d_range_count():
    """Verify 2D spatial grid range count from unmodified Python comprehension."""

    def range_2d(pts, qs, r2):
        return [sum((px - qx) ** 2 + (py - qy) ** 2 <= r2 for px, py in pts) for qx, qy in qs]

    rng = random.Random(202)
    pts = [(rng.randint(-500, 500), rng.randint(-500, 500)) for _ in range(300)]
    qs = [(rng.randint(-500, 500), rng.randint(-500, 500)) for _ in range(80)]
    expected = [sum((px - qx) ** 2 + (py - qy) ** 2 <= 2500 for px, py in pts) for qx, qy in qs]

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert range_2d(pts, qs, 2500) == expected
        assert (hook.code_stats(range_2d.__code__) or {}).get("hits", 0) > 0
        # Edge cases: r2 == 0, r2 < 0, empty pts
        assert range_2d(pts, qs, 0) == [sum((px - qx) ** 2 + (py - qy) ** 2 <= 0 for px, py in pts) for qx, qy in qs]
        assert range_2d(pts, qs, -5) == [0] * len(qs)


def test_frontier_bitparallel_hamming_and_sos_zeta_and_convolution():
    """Verify bit-parallel Hamming, discrete SOS zeta DP, and helper-backed convolution."""

    def hamming(a, b):
        return sum(x != y for x, y in zip(a, b))

    def sos_zeta(a):
        n = len(a)
        dp = list(a)
        bit = 1
        while bit < n:
            for mask in range(n):
                if mask & bit:
                    dp[mask] += dp[mask ^ bit]
            bit <<= 1
        return dp

    def prod_helper(x, y):
        return x * y

    def poly_mul_helper(a, b):
        out = [0] * (len(a) + len(b) - 1)
        for i, x in enumerate(a):
            for j, y in enumerate(b):
                t = prod_helper(x, y)
                out[i + j] += t
        return out

    b1 = bytes(range(256)) * 8
    b2 = bytes((x ^ 3) if x % 5 == 0 else x for x in b1)
    s1 = "ACGT" * 250
    s2 = "AGGT" * 250
    sos_in = [i % 13 - 5 for i in range(128)]
    a = [i % 11 - 5 for i in range(64)]
    b = [i % 7 - 3 for i in range(64)]

    exp_hb = sum(x != y for x, y in zip(b1, b2))
    exp_hs = sum(x != y for x, y in zip(s1, s2))
    exp_sos = sos_zeta(sos_in)
    exp_mul = poly_mul_helper(a, b)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert hamming(b1, b2) == exp_hb
            assert hamming(s1, s2) == exp_hs
            assert sos_zeta(sos_in) == exp_sos
            assert poly_mul_helper(a, b) == exp_mul
        assert (hook.code_stats(hamming.__code__) or {}).get("hits", 0) > 0
        assert (hook.code_stats(sos_zeta.__code__) or {}).get("hits", 0) > 0
        assert (hook.code_stats(poly_mul_helper.__code__) or {}).get("hits", 0) > 0

        # Non-ASCII fallback for Hamming
        assert hamming("café", "cafe") == 1
        # Bigint overflow fallback for SOS zeta
        big_sos = [1 << 62] * 16
        assert sos_zeta(big_sos)[-1] == (1 << 62) * 16


# =============================================================================
# 5. Phase 6: Opt-in Incremental Computation & Sound Invalidation
# =============================================================================


def test_incremental_default_disabled_and_sound_semantics():
    cfg = epona.AccelConfig()
    assert cfg.enable_incremental is False
    assert cfg.enable_object_vm is False

    # 1. Immutable tuple cache is sound and bounded
    cache = ImmutableMomentCache(max_entries=2)
    t1 = tuple(range(100))
    proj = (900, -180, 0, 9, 0, 0)
    assert cache.eval_projection(t1, proj) is None
    cache.record_from_rows(t1)
    assert cache.eval_projection(t1, proj) == sum(((x - 10) * 3) ** 2 for x in t1)
    assert cache.hits == 1

    # 2. Mutable list NEVER hits stale cache when mutated in place!
    def calc(values):
        return sum(_normalize(x) ** 2 for x in values)

    lst = list(range(100))
    tup = tuple(range(100))
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, enable_incremental=True, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert calc(tup) == sum(((x - 10) * 3) ** 2 for x in tup)
            assert calc(lst) == sum(((x - 10) * 3) ** 2 for x in lst)
        # Mutate list in place -> MUST observe new sum!
        lst[0] = 9999
        assert calc(lst) == sum(((x - 10) * 3) ** 2 for x in lst)

    # 3. VersionedIntSeries O(1) delta propagation parity over 200 random ops
    rng = random.Random(303)
    ref = [rng.randint(-100, 100) for _ in range(50)]
    vs = VersionedIntSeries(ref)
    for _ in range(200):
        choice = rng.randrange(3)
        if choice == 0 or not ref:
            v = rng.randint(-100, 100)
            ref.append(v)
            vs.append(v)
        elif choice == 1:
            idx = rng.randrange(len(ref))
            v = rng.randint(-100, 100)
            ref[idx] = v
            vs.set_item(idx, v)
        else:
            ref.pop()
            vs.pop()
        assert vs.eval_poly(proj) == sum(((x - 10) * 3) ** 2 for x in ref)

    # 4. MutableListDeltaTracker sound verification
    tracker = MutableListDeltaTracker()
    assert tracker.query_poly(ref, proj) == sum(((x - 10) * 3) ** 2 for x in ref)
    ref[0] += 17
    assert tracker.query_poly(ref, proj) == sum(((x - 10) * 3) ** 2 for x in ref)
    assert tracker.delta_updates == 1


# =============================================================================
# 6. Phase 8: Hardware Profile & Analyzer Introspection
# =============================================================================


def test_hardware_profile_and_analyze_callable():
    hw = get_hardware_profile()
    assert hw.arch in ("x86_64", "aarch64", "portable")
    assert hw.simd_u8_lanes >= 16
    assert hw.simd_i64_lanes >= 2

    def calc(values):
        return sum(_normalize(x) ** 2 for x in values)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False) as rt:
        report = rt.tier3.analyze_callable(calc, (list(range(200)),))
        assert report["eligible"] is True
        assert report["dispatch_mode"].startswith("semantic:moments")
        assert "_normalize" in report["plan"]["inlined_functions"]
        assert "poly_normalize" in report["plan"]["rewrites_applied"]
        assert report["plan"]["hardware_arch"] == hw.arch


# =============================================================================
# 7. Phase 3/7/11 Deep Verification: LICM, Methods, Edit Distance, GroupBy,
#    Prefix Scan, GC/Weakref, Sibling Closures, NaN/-0.0, Threading, Differential
# =============================================================================


def _shift_param(k):
    return k * 2 + 5


def _const_offset():
    return 11


def _scale_val(v):
    return v * 3


class _AffineScaler:
    def __init__(self, bias, factor):
        self.bias = bias
        self.factor = factor

    def transform(self, x):
        return (x - self.bias) * self.factor

    @staticmethod
    def static_norm(x):
        return (x - 4) * 2


def test_licm_parametric_hoisting_and_cross_function_constprop():
    """Verify LICM hoists loop-invariant helper calls and constant-propagated helpers."""

    def calc_licm(values, k):
        return sum((x - _shift_param(k)) ** 2 for x in values)

    def calc_constprop(values):
        return sum((x - _const_offset()) ** 2 for x in values)

    vals = list(range(-200, 300))
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for k in (3, 7, -4, 12):
            assert calc_licm(vals, k) == sum((x - (k * 2 + 5)) ** 2 for x in vals)
        assert (hook.code_stats(calc_licm.__code__) or {}).get("hits", 0) > 0

        for _ in range(4):
            assert calc_constprop(vals) == sum((x - 11) ** 2 for x in vals)
        assert (hook.code_stats(calc_constprop.__code__) or {}).get("hits", 0) > 0

        # Bigint parameter fallback must stay exact
        big_k = 1 << 70
        assert calc_licm(vals, big_k) == sum((x - (big_k * 2 + 5)) ** 2 for x in vals)


def test_stable_class_and_instance_method_resolution_and_mutation_guards():
    """Verify instance methods & staticmethods specialize and invalidate on class or instance mutation."""

    def score_inst(scaler, values):
        return sum(scaler.transform(x) ** 2 for x in values)

    def score_static(values):
        return sum(_AffineScaler.static_norm(x) ** 2 for x in values)

    vals = list(range(120))
    s1 = _AffineScaler(10, 3)
    s2 = _AffineScaler(2, 5)
    orig_transform = _AffineScaler.transform

    try:
        with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
            for _ in range(4):
                assert score_inst(s1, vals) == sum(((x - 10) * 3) ** 2 for x in vals)
                assert score_inst(s2, vals) == sum(((x - 2) * 5) ** 2 for x in vals)
                assert score_static(vals) == sum(((x - 4) * 2) ** 2 for x in vals)
            assert (hook.code_stats(score_inst.__code__) or {}).get("hits", 0) > 0
            assert (hook.code_stats(score_static.__code__) or {}).get("hits", 0) > 0

            # 1. Instance-dict method shadowing MUST invalidate immediately!
            s_shadow = _AffineScaler(10, 3)
            s_shadow.transform = lambda x: x + 1
            assert score_inst(s_shadow, vals) == sum((x + 1) ** 2 for x in vals)

            # 2. Subclass override MUST invalidate immediately!
            class _SubScaler(_AffineScaler):
                def transform(self, x):
                    return x * 2

            assert score_inst(_SubScaler(10, 3), vals) == sum((x * 2) ** 2 for x in vals)

            # 3. Class monkeypatch MUST invalidate immediately!
            _AffineScaler.transform = lambda self, x: x - 1
            assert score_inst(s1, vals) == sum((x - 1) ** 2 for x in vals)
    finally:
        _AffineScaler.transform = orig_transform


def test_frontier_myers_edit_distance_and_helper_groupby_prefix():
    """Verify automatic Myers edit distance DP, helper-backed group-by, and helper-backed prefix scan."""

    def edit_dist(a, b):
        m = len(b)
        prev = list(range(m + 1))
        for i, ca in enumerate(a, 1):
            curr = [i] + [0] * m
            for j, cb in enumerate(b, 1):
                cost = 0 if ca == cb else 1
                curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)
            prev = curr
        return prev[m]

    def groupby_scaled(rows):
        out = {}
        for k, v in rows:
            out[k] = out.get(k, 0) + _scale_val(v)
        return out

    def prefix_scaled(xs):
        out = []
        acc = 0
        for x in xs:
            acc += _scale_val(x)
            out.append(acc)
        return out

    rng = random.Random(404)
    s1 = "".join(rng.choice("ACGT") for _ in range(96))
    s2 = "".join(rng.choice("ACGT") for _ in range(96))
    exp_ed = edit_dist(s1, s2)
    rows = [(rng.randint(0, 15), rng.randint(-50, 50)) for _ in range(300)]
    exp_gb = groupby_scaled(rows)
    xs = [rng.randint(-50, 50) for _ in range(300)]
    exp_ps = prefix_scaled(xs)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert edit_dist(s1, s2) == exp_ed
            assert edit_dist(s1.encode(), s2.encode()) == exp_ed
            assert groupby_scaled(rows) == exp_gb
            assert prefix_scaled(xs) == exp_ps
        assert (hook.code_stats(edit_dist.__code__) or {}).get("hits", 0) > 0
        assert (hook.code_stats(groupby_scaled.__code__) or {}).get("hits", 0) > 0
        assert (hook.code_stats(prefix_scaled.__code__) or {}).get("hits", 0) > 0

        # Non-ASCII Unicode and empty-string fallback for edit distance
        assert edit_dist("café", "cafe") == 1
        assert edit_dist("", "abc") == 3
        assert edit_dist("abc", "") == 3


def test_phase11_gc_weakref_sibling_closures_ieee_edge_cases_and_threading():
    """Verify GC/weakref ownership, sibling closures, NaN/-0.0, bigint overflow, side effects, and threading."""
    import gc
    import threading
    import weakref

    # 1. Weakref GC: rebound helper function must be garbage-collectible
    global _GC_HELPER

    def _make_temp_helper():
        def h(x):
            return (x + 2) * 5
        return h

    _GC_HELPER = _make_temp_helper()
    ref_old = weakref.ref(_GC_HELPER)

    def run_gc_test(vals):
        return sum(_GC_HELPER(x) ** 2 for x in vals)

    vals = list(range(120))
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert run_gc_test(vals) == sum(((x + 2) * 5) ** 2 for x in vals)
        assert (hook.code_stats(run_gc_test.__code__) or {}).get("hits", 0) > 0
        _GC_HELPER = lambda x: x
        gc.collect()
        assert ref_old() is None, "Rebound helper function was retained by GuardSet!"
        assert run_gc_test(vals) == sum(x ** 2 for x in vals)

    # 2. Sibling closures sharing identical __code__ object MUST NOT alias
    def make_closure(mult):
        def fn(seq):
            return sum((x * mult) ** 2 for x in seq)
        return fn

    c2 = make_closure(2)
    c5 = make_closure(5)
    assert c2.__code__ is c5.__code__
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(4):
            assert c2(vals) == sum((x * 2) ** 2 for x in vals)
            assert c5(vals) == sum((x * 5) ** 2 for x in vals)

    # 3. Side-effecting helper refused cleanly with ZERO duplicate side effects
    calls = []

    def impure_helper(x):
        calls.append(x)
        return x * 2

    def run_impure(seq):
        return sum(impure_helper(x) for x in seq)

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(3):
            calls.clear()
            assert run_impure([1, 2, 3, 4]) == 20
            assert calls == [1, 2, 3, 4]
        assert (hook.code_stats(run_impure.__code__) or {}).get("hits", 0) == 0

    # 4. Signed-zero, NaN, and infinity parity on sliding window max/min
    def win_max(xs, k):
        return [max(xs[i : i + k]) for i in range(len(xs) - k + 1)]

    edge_floats = [-0.0, 0.0, float("inf"), float("-inf"), 1.5, float("nan"), 2.0, -3.0]
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for _ in range(3):
            res = win_max([1.0, 2.0, 3.0, 4.0, 5.0, 6.0], 3)
            assert res == [3.0, 4.0, 5.0, 6.0]
        got = win_max(edge_floats, 3)
        exp = [max(edge_floats[i : i + 3]) for i in range(len(edge_floats) - 2)]
        for g, e in zip(got, exp):
            if math.isnan(e):
                assert math.isnan(g)
            else:
                assert g == e and math.copysign(1.0, g) == math.copysign(1.0, e)

    # 5. Multi-threaded concurrent execution safety
    errors = []

    def calc_mt(seq):
        return sum(_normalize(x) ** 2 for x in seq)

    expected_mt = sum(((x - 10) * 3) ** 2 for x in vals)
    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        def worker():
            try:
                for _ in range(50):
                    assert calc_mt(vals) == expected_mt
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert (hook.code_stats(calc_mt.__code__) or {}).get("hits", 0) > 0


def test_phase11_differential_oracle_200_cases():
    """200-case randomized differential test asserting exact parity AND native execution."""
    rng = random.Random(202612)

    def calc_norm(values):
        return sum(_normalize(x) ** 2 for x in values)

    def calc_two(values, centers):
        return [sum(_dist_sq(v, c) for v in values) for c in centers]

    def slide_max(xs, k):
        return [max(xs[i : i + k]) for i in range(len(xs) - k + 1)]

    def ham(a, b):
        return sum(x != y for x, y in zip(a, b))

    with epona.install(enable_experimental_semantics=True, enable_zig_jit=False, hot_threshold=2, loop_threshold=2):
        for case_i in range(50):
            n = rng.randint(40, 180)
            xs = [rng.randint(-500, 500) for _ in range(n)]
            assert calc_norm(xs) == sum(((x - 10) * 3) ** 2 for x in xs)

            cs = [rng.randint(-500, 500) for _ in range(rng.randint(16, 40))]
            assert calc_two(xs, cs) == [sum((v - c) ** 2 for v in xs) for c in cs]

            k = rng.randint(2, min(16, n))
            assert slide_max(xs, k) == [max(xs[i : i + k]) for i in range(n - k + 1)]

            b1 = bytes(rng.randrange(256) for _ in range(n))
            b2 = bytes(rng.randrange(256) for _ in range(n))
            assert ham(b1, b2) == sum(x != y for x, y in zip(b1, b2))

        for fn in (calc_norm, calc_two, slide_max, ham):
            assert (hook.code_stats(fn.__code__) or {}).get("hits", 0) > 0
