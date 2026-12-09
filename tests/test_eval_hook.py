"""Tests for CPython 3.12 PEP 523 eval-frame hook, refcounts, PIC, and watchers."""

from __future__ import annotations

import gc
import sys

import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, core, hook

pytestmark = pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")


def test_eval_hook_refcount_neutrality():
    def sum_loop(xs):
        s = 0
        for x in xs:
            s += x
        return s

    xs = [1, 2, 3, 4, 5, 6, 7, 8]
    gc.collect()
    rc_xs_before = sys.getrefcount(xs)
    rc_fn_before = sys.getrefcount(sum_loop)

    with epona.install(hot_threshold=4, loop_threshold=2):
        for _ in range(20000):
            assert sum_loop(xs) == 36
        # Trigger fallback via arbitrary precision int
        assert sum_loop([1, 2, 10**30]) == 10**30 + 3
        st = hook.code_stats(sum_loop.__code__)
        assert st["hits"] >= 19998
        assert st["guard_fails"] == 1

    gc.collect()
    assert sys.getrefcount(xs) == rc_xs_before
    assert sys.getrefcount(sum_loop) == rc_fn_before


def test_polymorphic_inline_cache_int_and_float():
    def poly_scale(x, n):
        acc = x
        for _ in range(n):
            acc = acc + x
        return acc

    with epona.install(hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            assert poly_scale(3, 10) == 33
            assert type(poly_scale(3, 10)) is int
        for _ in range(5):
            assert poly_scale(1.5, 10) == 16.5
            assert type(poly_scale(1.5, 10)) is float
        st = hook.code_stats(poly_scale.__code__)
        assert st["pic_count"] == 2
        assert st["hits"] >= 8
        # Third unsupported type falls back cleanly without breaking
        assert poly_scale("a", 3) == "aaaa"


def test_fine_grained_global_watcher_invalidation():
    ns = {"FACTOR": 2, "UNRELATED": 0}
    exec(
        "def scale_it(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i * FACTOR\n"
        "    return s\n",
        ns,
    )
    fn = ns["scale_it"]

    with epona.install(hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            assert fn(100) == sum(i * 2 for i in range(100))
        inv_before = hook.get_stats()["invalidations"]
        gf_before = hook.code_stats(fn.__code__)["guard_fails"]
        # Mutating an unrelated module global MUST NOT trigger spurious watcher invalidation on 3.12+
        ns["UNRELATED"] = 999
        assert fn(100) == sum(i * 2 for i in range(100))
        if sys.version_info >= (3, 12):
            assert hook.get_stats()["invalidations"] == inv_before

        # Mutating watched global FACTOR MUST immediately invalidate and preserve exact semantics!
        ns["FACTOR"] = 5
        assert fn(100) == sum(i * 5 for i in range(100))
        if sys.version_info >= (3, 12):
            assert hook.get_stats()["invalidations"] > inv_before
        else:
            # CPython 3.11 uses ma_version_tag dict-version guards instead of PyDict_Watch
            assert hook.code_stats(fn.__code__)["guard_fails"] > gf_before


def test_closure_cell_mutation_guard():
    def make_linear(m, b):
        def f(x):
            return m * x + b

        def update(new_m, new_b):
            nonlocal m, b
            m = new_m
            b = new_b

        return f, update

    f, update = make_linear(3, 7)
    with epona.install(hot_threshold=4, loop_threshold=2):
        for _ in range(10):
            assert f(10) == 37
        update(10, -5)
        assert f(10) == 95
        for _ in range(10):
            assert f(4) == 35


def test_compact_cold_metadata_and_telemetry_levels():
    sizes = hook.meta_sizes()
    assert sizes["code_meta_bytes"] <= 32
    assert sizes["spec_state_bytes"] < 512

    # Statically ineligible code shapes (varargs, generator) should not crash or allocate SpecState
    def with_varargs(*args):
        return len(args)

    def gen_fn(n):
        for i in range(n):
            yield i

    def add_one(x):
        return x + 1

    # telemetry_level=0: fast path skips counter increments while still executing natively
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=0):
        assert with_varargs(1, 2, 3) == 3
        assert list(gen_fn(3)) == [0, 1, 2]
        for _ in range(10):
            assert add_one(41) == 42
        st0 = hook.code_stats(add_one.__code__)
        assert st0["state"] == 1
        assert st0["hits"] == 0
        assert st0["total_native_ns"] == 0

    # telemetry_level=1 (default): counters enabled, zero timing
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=1):
        for _ in range(10):
            assert add_one(41) == 42
        st1 = hook.code_stats(add_one.__code__)
        assert st1["hits"] >= 5
        assert st1["total_native_ns"] == 0

    # telemetry_level=2 (sampled timing: 1 in 64)
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=2):
        for _ in range(150):
            assert add_one(41) == 42
        st2 = hook.code_stats(add_one.__code__)
        assert st2["hits"] >= 140
        assert st2["total_native_ns"] > 0

    # telemetry_level=3 (detailed timing: every native hit)
    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2, telemetry_level=3):
        for _ in range(20):
            assert add_one(41) == 42
        st3 = hook.code_stats(add_one.__code__)
        assert st3["hits"] >= 15
        assert st3["total_native_ns"] > 0


def test_representation_aware_pic_alternating_list_and_tuple():
    """LIST_I64 and LIST_F64 (and TUPLE_I64/TUPLE_F64) must coexist in PIC without suppressing compilation."""
    def sum_seq(xs):
        acc = 0
        for x in xs:
            acc = acc + x
        return acc

    ints = [1, 2, 3, 4, 5]
    floats = [1.5, 2.5, 3.5, 4.5]
    t_ints = (10, 20, 30)
    t_floats = (0.5, 1.5, 2.5)

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        # Specialize list[int] first
        for _ in range(5):
            assert sum_seq(ints) == 15
            assert type(sum_seq(ints)) is int
        # Now call with list[float]: outer type `list` matches, but elem_kind differs!
        # Must NOT suppress specialization -> must add 2nd PIC entry!
        for _ in range(5):
            assert sum_seq(floats) == 12.0
            assert type(sum_seq(floats)) is float
        st_mid = hook.code_stats(sum_seq.__code__)
        assert st_mid["pic_count"] == 2
        gf_mid = st_mid["guard_fails"]

        # Alternating calls must hit natively with ZERO additional guard_fails!
        for _ in range(20):
            assert sum_seq(ints) == 15
            assert sum_seq(floats) == 12.0
        st_alt = hook.code_stats(sum_seq.__code__)
        assert st_alt["guard_fails"] == gf_mid
        assert st_alt["hits"] >= st_mid["hits"] + 40

        # Empty list must fall back safely with exact int 0
        res_empty = sum_seq([])
        assert res_empty == 0 and type(res_empty) is int

        # Tuple int & float also specialize up to MAX_PIC_ENTRIES=4
        for _ in range(5):
            assert sum_seq(t_ints) == 60
            assert sum_seq(t_floats) == 4.5
        st_all = hook.code_stats(sum_seq.__code__)
        assert st_all["pic_count"] == 4

        # Heterogeneous input triggers clean value deopt -> Python TypeError
        with pytest.raises(TypeError):
            sum_seq([1, "bad"])


def test_signature_rejection_never_poisons_code_and_pic_promotion():
    """Unsupported initial signatures (empty, dict, bigint, mixed) must NOT blacklist the code object."""
    def double_val(x):
        return x + x

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        hook.reset_stats()
        # Hammer with unsupported dict, bigint, and mixed list first (well past hot_threshold!)
        for _ in range(10):
            assert double_val([1, "a"]) == [1, "a", 1, "a"]
        for _ in range(10):
            assert double_val(10**30) == 2 * (10**30)
        for _ in range(10):
            assert double_val([]) == []
        st_rej = hook.code_stats(double_val.__code__)
        assert st_rej["state"] != 2  # MUST NOT be STATE_BLACKLISTED!
        assert st_rej["rejected_sigs"] >= 2

        # Now call with supported int -> MUST specialize and hit natively!
        for _ in range(10):
            assert double_val(21) == 42
        st_int = hook.code_stats(double_val.__code__)
        assert st_int["state"] == 1
        assert st_int["pic_count"] == 1
        assert st_int["hits"] >= 8

        # Now call heavily with float -> must add 2nd PIC entry AND promote to mono!
        for _ in range(50):
            assert double_val(2.5) == 5.0
        st_f = hook.code_stats(double_val.__code__)
        assert st_f["pic_count"] == 2
        assert st_f["hits"] >= 55
        gstats = hook.get_stats()
        assert gstats["pic_promotions"] >= 1


def test_observe_value_type_zero_slice_allocation():
    import tracemalloc
    from epona.tier3.types import TypeKind, observe_value_type

    big_list = list(range(10000))
    big_tuple = tuple(float(i) for i in range(10000))
    assert observe_value_type(big_list) == TypeKind.LIST_I64
    assert observe_value_type(big_tuple) == TypeKind.TUPLE_F64

    tracemalloc.start()
    s0 = tracemalloc.take_snapshot()
    for _ in range(200):
        assert observe_value_type(big_list) == TypeKind.LIST_I64
        assert observe_value_type(big_tuple) == TypeKind.TUPLE_F64
    cur, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    # Zero slice allocations -> peak Python allocation during 400 observations is tiny (< 4 KiB)
    assert peak < 4096


def test_per_namespace_dict_epoch_zero_collateral_invalidation():
    """Mutating watched key FACTOR in module A must cause ZERO guard fails in module B."""
    ns_a = {"FACTOR": 2}
    ns_b = {"FACTOR": 3}
    src = (
        "def scale(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i * FACTOR\n"
        "    return s\n"
    )
    exec(src, ns_a)
    exec(src, ns_b)
    fn_a = ns_a["scale"]
    fn_b = ns_b["scale"]

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        for _ in range(5):
            assert fn_a(50) == sum(i * 2 for i in range(50))
            assert fn_b(50) == sum(i * 3 for i in range(50))
        gf_b_before = hook.code_stats(fn_b.__code__)["guard_fails"]
        hits_b_before = hook.code_stats(fn_b.__code__)["hits"]

        # Mutate FACTOR in module A 5 times — module B MUST have ZERO collateral guard fails!
        for factor in (5, 7, 11, 13, 17):
            ns_a["FACTOR"] = factor
            assert fn_a(50) == sum(i * factor for i in range(50))
            assert fn_b(50) == sum(i * 3 for i in range(50))

        st_b = hook.code_stats(fn_b.__code__)
        assert st_b["guard_fails"] == gf_b_before
        assert st_b["hits"] >= hits_b_before + 5


def test_custom_builtins_and_dict_dealloc_cleanup():
    """Custom builtins dict isolation and automatic PyDict_EVENT_DEALLOCATED table cleanup."""
    import builtins as _b

    custom_b = dict(_b.__dict__)
    ns_custom = {"__builtins__": custom_b}
    ns_std = {"__builtins__": _b.__dict__}
    src = (
        "def sum_len(xs):\n"
        "    return len(xs) + xs[0]\n"
    )
    exec(src, ns_custom)
    exec(src, ns_std)
    f_custom = ns_custom["sum_len"]
    f_std = ns_std["sum_len"]

    with epona.install(enable_tier1=False, enable_tier2=False, hot_threshold=4, loop_threshold=2):
        xs = [10, 20, 30]
        for _ in range(6):
            assert f_custom(xs) == 13
            assert f_std(xs) == 13
        gf_std_before = hook.code_stats(f_std.__code__)["guard_fails"]

        # Mutate custom builtins dict -> invalidates f_custom, NOT f_std!
        custom_b["len"] = lambda seq: 100
        assert f_custom(xs) == 110
        assert f_std(xs) == 13
        assert hook.code_stats(f_std.__code__)["guard_fails"] == gf_std_before

        # Ephemeral watched dict creation & deallocation cleanup (PyDict_Watch: CPython 3.12+)
        if sys.version_info >= (3, 12):
            watched_before = hook.get_stats()["watched_dicts_count"]
            ephemeral_ns = {"K": 7}
            exec("def ephem(x):\n    return x * K\n", ephemeral_ns)
            efn = ephemeral_ns["ephem"]
            for _ in range(6):
                assert efn(3) == 21
            assert hook.get_stats()["watched_dicts_count"] >= watched_before + 1
            hook.reset_code(efn.__code__)
            del efn, ephemeral_ns
            gc.collect()
            assert hook.get_stats()["watched_dicts_count"] <= watched_before


def test_profitability_model_skips_tiny_helpers_and_enforces_budget(tmp_path):
    """Profitability model must skip tiny loop-free helpers at default hot_threshold=16 while admitting loops."""
    from epona.config import AccelConfig

    def tiny_add(x):
        return x + 1

    def real_loop(n):
        s = 0
        for i in range(n):
            s += (i ^ 1) * 3
        return s

    cfg = AccelConfig(cache_dir=tmp_path / "cache", enable_tier1=False, enable_tier2=False, hot_threshold=16, loop_threshold=2)
    with epona.AcceleratorRuntime(cfg) as rt:
        for _ in range(30):
            assert tiny_add(5) == 6
        for _ in range(5):
            assert real_loop(500) == sum((i ^ 1) * 3 for i in range(500))
        st = rt.stats()["tier3"]
        tiny_recs = [f for f in st["functions"] if f["qualname"].endswith("tiny_add")]
        loop_recs = [f for f in st["functions"] if f["qualname"].endswith("real_loop")]
        assert tiny_recs and "[unprofitable]" in tiny_recs[0]["reason"]
        assert loop_recs and loop_recs[0]["tier"] == "tier3-zig"
        assert hook.code_stats(real_loop.__code__)["hits"] >= 3

    # Budget enforcement: max_compiled_per_process=0 rejects cold JIT cleanly
    def another_loop(n):
        s = 0
        for i in range(n):
            s += (i ^ 1) * 7 + 1
        return s

    cfg_zero = AccelConfig(
        cache_dir=tmp_path / "cache_zero",
        enable_tier1=False,
        enable_tier2=False,
        hot_threshold=16,
        loop_threshold=2,
        max_compiled_per_process=0,
    )
    with epona.AcceleratorRuntime(cfg_zero) as rt2:
        for _ in range(5):
            assert another_loop(100) == sum((i ^ 1) * 7 + 1 for i in range(100))
        recs = [f for f in rt2.stats()["tier3"]["functions"] if f["qualname"].endswith("another_loop")]
        assert recs and "[budget_exhausted]" in recs[0]["reason"]


def test_tier2_isolation_does_not_import_tier1():
    """Installing Tier 2 alone must NOT import epona.tier1.registry or builtin_kernels."""
    import subprocess
    code = (
        "import sys, epona\n"
        "with epona.install(enable_tier1=False, enable_tier2=True, enable_tier3=False):\n"
        "    assert 'epona.tier1.registry' not in sys.modules\n"
        "    assert 'epona.tier1.builtin_kernels' not in sys.modules\n"
        "    assert 'dataclasses' not in sys.modules\n"
        "    assert 'pathlib' not in sys.modules\n"
        "print('ISOLATION_OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "ISOLATION_OK" in res.stdout


def test_p0_1_zero_import_c_screening_and_selective_vectorcall():
    """Unsupported workloads (JSON decode, dict ops, f-strings) must reject in C with 0 triggers and 0 lifter imports."""
    import subprocess
    code = (
        "import json, sys, epona\n"
        "def decode_json(doc): return json.loads(doc)\n"
        "def dict_op(d, k):\n"
        "    d[k] = d.get(k, 0) + 1\n"
        "    return d[k]\n"
        "def str_fmt(a, b): return f'{a}:{b}'\n"
        "doc = json.dumps([{'name': f'r-{i}', 'n': i} for i in range(32)])\n"
        "d = {'a': 0}\n"
        "with epona.install(enable_zig_jit=False, hot_threshold=4, loop_threshold=2) as rt:\n"
        "    for _ in range(30):\n"
        "        assert len(decode_json(doc)) == 32\n"
        "        dict_op(d, 'a')\n"
        "        assert str_fmt('x', 1) == 'x:1'\n"
        "    st = rt.stats()['tier3']\n"
        "    assert st['compile_triggers'] == 0, st\n"
        "    assert st['rejected'] == 0, st\n"
        "    assert 'epona.tier3.lifter' not in sys.modules\n"
        "    assert 'dataclasses' not in sys.modules\n"
        "print('ZERO_IMPORT_SCREEN_OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "ZERO_IMPORT_SCREEN_OK" in res.stdout


def test_p0_1_dynamic_func_creation_and_compiler_free_generation_reset(tmp_path):
    """Functions created dynamically via exec/def while installed must specialize on 3.12+ despite co_version."""
    from epona.config import AccelConfig

    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False, hot_threshold=4, loop_threshold=2):
        ns = {}
        exec("def dyn_sum(n):\n    s = 0\n    for i in range(n):\n        s += i\n    return s\n", ns)
        dyn_sum = ns["dyn_sum"]
        for _ in range(6):
            assert dyn_sum(100) == 4950
        st = hook.code_stats(dyn_sum.__code__)
        assert st is not None and st["hits"] >= 4, st

    # Loop-free function skipped in compiler_free mode must still specialize in a subsequent JIT runtime.
    def add_mul(x, y):
        return (x + y) * 3

    cfg_cf = AccelConfig(cache_dir=tmp_path / "cf", enable_tier1=False, enable_tier2=False,
                         enable_zig_jit=False, hot_threshold=4, loop_threshold=2)
    with epona.AcceleratorRuntime(cfg_cf):
        for _ in range(8):
            assert add_mul(2, 5) == 21

    cfg_jit = AccelConfig(cache_dir=tmp_path / "jit", enable_tier1=False, enable_tier2=False,
                          enable_zig_jit=True, hot_threshold=4, loop_threshold=2)
    with epona.AcceleratorRuntime(cfg_jit):
        for _ in range(8):
            assert add_mul(2, 5) == 21
        st2 = hook.code_stats(add_mul.__code__)
        assert st2 is not None and st2["hits"] >= 4, st2


def test_p0_3_call_one_zero_import_fast_match_and_direct_affine_capsule():
    """Call-1 pure-C structural matcher must attach range_sum, affine, floor_sum, and sum_loop with 0 lifter imports."""
    import subprocess

    code = (
        "import sys, epona\n"
        "def rsum(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i\n"
        "    return s\n"
        "def raff(a, b, step, sc, bi, seed):\n"
        "    t = seed\n"
        "    for i in range(a, b, step):\n"
        "        t += sc * i + bi\n"
        "    return t\n"
        "def rflr(a, b, step, sc, bi, div, seed):\n"
        "    t = seed\n"
        "    for i in range(a, b, step):\n"
        "        t += (sc * i + bi) // div\n"
        "    return t\n"
        "def sseq(xs):\n"
        "    s = 0\n"
        "    for x in xs:\n"
        "        s += x\n"
        "    return s\n"
        "def bsum(xs):\n"
        "    return sum(xs)\n"
        "xs = list(range(1000))\n"
        "with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False, loop_threshold=2) as rt:\n"
        "    assert rsum(10000) == 49995000\n"
        "    assert raff(0, 1000, 1, 3, 7, 5) == 5 + 3 * 499500 + 7000\n"
        "    assert rflr(0, 1000, 1, 17, 5, 97, 0) == sum((17 * i + 5) // 97 for i in range(1000))\n"
        "    assert sseq(xs) == 499500\n"
        "    assert bsum(xs) == 499500\n"
        "    for fn in (rsum, raff, rflr, sseq, bsum):\n"
        "        cs = epona.hook.code_stats(fn.__code__)\n"
        "        assert cs is not None and cs['hits'] == 1, (fn.__name__, cs)\n"
        "    st = rt.stats()['tier3']\n"
        "    assert st['compile_triggers'] == 0, st\n"
        "    assert st['fast_kernel_matches'] == 5, st\n"
        "    assert 'epona.tier3.lifter' not in sys.modules\n"
        "print('CALL1_FAST_MATCH_OK')\n"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert "CALL1_FAST_MATCH_OK" in res.stdout

    # Direct make_affine_kernel capsule smoke check (P1.1)
    cap = core.make_affine_kernel((0, (0,), 1, 3, 7, 0))
    assert cap is not None
    cap_fl = core.make_affine_kernel((0, (0,), 1, 17, 5, 0, 97))
    assert cap_fl is not None
    assert core.make_affine_kernel((0, (0,), 1, 1 << 90, 0, 0)) is None






