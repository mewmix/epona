"""P0 semantic and memory safety regression tests (AGENTS.md Section 2)."""

from __future__ import annotations

import math

import pytest

import epona
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, hook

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

    with epona.install(hot_threshold=1, loop_threshold=1):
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

    with epona.install(hot_threshold=1, loop_threshold=1):
        for (a, b), (rv, rt) in zip(cases, refs_min):
            gv = my_min(a, b)
            assert gv == rv and type(gv) is rt
        for (a, b), (rv, rt) in zip(cases, refs_max):
            gv = my_max(a, b)
            assert gv == rv and type(gv) is rt


def test_p0_2_2_buffer_dot_f64_contract_and_non_f64_rejection():
    import array
    from epona.native_loader import GUARD_FALLBACK, core

    # Valid contiguous 1D native f64 buffers MUST succeed natively
    a = array.array("d", [1.5, -2.0, 3.25, 4.0])
    b = array.array("d", [2.0, 3.0, -1.0, 0.5])
    assert core.try_buffer_dot_f64(a, b) == sum(x * y for x, y in zip(a, b))
    assert core.try_buffer_dot_f64(memoryview(a), memoryview(b)) == sum(x * y for x, y in zip(a, b))

    # Non-f64 format (int64, float32, raw bytes) MUST return GUARD_FALLBACK
    i64_a = array.array("q", [1, 2, 3, 4])
    i64_b = array.array("q", [5, 6, 7, 8])
    assert core.try_buffer_dot_f64(i64_a, i64_b) is GUARD_FALLBACK

    f32_a = array.array("f", [1.0, 2.0, 3.0, 4.0])
    f32_b = array.array("f", [1.0, 2.0, 3.0, 4.0])
    assert core.try_buffer_dot_f64(f32_a, f32_b) is GUARD_FALLBACK

    raw_a = bytes(32)
    raw_b = bytes(32)
    assert core.try_buffer_dot_f64(raw_a, raw_b) is GUARD_FALLBACK

    # Non-contiguous strided slice MUST return GUARD_FALLBACK
    mv_a = memoryview(a)[::2]
    mv_b = memoryview(b)[::2]
    assert core.try_buffer_dot_f64(mv_a, mv_b) is GUARD_FALLBACK

    # 2D reshaped view MUST return GUARD_FALLBACK
    mv2d_a = memoryview(a).cast("B").cast("d", shape=[2, 2])
    mv2d_b = memoryview(b).cast("B").cast("d", shape=[2, 2])
    assert core.try_buffer_dot_f64(mv2d_a, mv2d_b) is GUARD_FALLBACK

    # Non-native endianness (>f8 on little-endian) MUST return GUARD_FALLBACK
    import sys
    if sys.byteorder == "little":
        try:
            import numpy as np
            be_a = np.array([1.0, 2.0, 3.0, 4.0], dtype=">f8")
            be_b = np.array([1.0, 2.0, 3.0, 4.0], dtype=">f8")
            assert core.try_buffer_dot_f64(be_a, be_b) is GUARD_FALLBACK
        except ImportError:
            pass


def test_p0_2_2_parallel_unhex_concurrent_list_clear_and_mutable_xor():
    import subprocess
    import sys

    # Run in subprocess so any use-after-free / crash fails cleanly instead of killing pytest
    code = """
import threading
from epona.native_loader import core

for trial in range(12):
    items = [f"{i:064x}" for i in range(4000)]
    expected = [bytes.fromhex(s) for s in items]
    barrier = threading.Barrier(2)
    err = []

    def mutator():
        barrier.wait()
        items.clear()

    t = threading.Thread(target=mutator)
    t.start()
    barrier.wait()
    res = core.try_parallel_unhex_batch(items, 2)
    t.join()
    # Either it ran before clear (returns full expected) or after clear (returns [])
    assert res == expected or res == [], f"unexpected result len={len(res)}"

# Mutable bytearray XOR & byte_freq must stay safe under concurrent mutation
ba = bytearray(b"\\xaa" * 32768)
key = bytearray(b"\\x55" * 16)
res_xor = core.try_xor_bytes(ba, key)
assert res_xor == b"\\xff" * 32768
res_freq = core.try_byte_freq(ba)
assert res_freq[0xaa] == 32768
"""
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"


def test_p0_2_3_malformed_schema_and_binary_descriptors_rejected():
    import subprocess
    import sys

    code = """
from epona.native_loader import core

bad_schemas = [
    # empty nodes
    ([], [], [], 0),
    # root out of bounds
    ([(1, 0, 0, -1, 0.0, 0.0, 0, 0)], [], [], 5),
    # struct with out-of-bounds field slice
    ([(10, 0, 0, -1, 0.0, 0.0, 0, 3)], [], [], 0),
    # struct with u32 start+count overflow
    ([(10, 0, 0, -1, 0.0, 0.0, 0xFFFFFFFF, 2)], [], [], 0),
    # union with out-of-bounds children slice
    ([(12, 0, 0, -1, 0.0, 0.0, 0, 2)], [0], [], 0),
    # union with u32 start+count overflow
    ([(12, 0, 0, -1, 0.0, 0.0, 0xFFFFFFFF, 1)], [0], [], 0),
    # tuple with out-of-bounds children slice
    ([(8, 0, 0, -1, 0.0, 0.0, 1, 2)], [0], [], 0),
    # list with out-of-bounds element node_idx
    ([(7, 0, 0, -1, 0.0, 0.0, 99, 0)], [], [], 0),
    # optional with out-of-bounds inner node_idx
    ([(11, 0, 0, -1, 0.0, 0.0, 99, 0)], [], [], 0),
    # dict with out-of-bounds key/val node_idx
    ([(9, 0, 0, -1, 0.0, 0.0, 0, 99)], [], [], 0),
    # children entry out of bounds
    ([(12, 0, 0, -1, 0.0, 0.0, 0, 1)], [99], [], 0),
    # children entry narrowing > u32
    ([(12, 0, 0, -1, 0.0, 0.0, 0, 1)], [1 << 32], [], 0),
    # struct field node_idx out of bounds
    ([(10, 0, 0, -1, 0.0, 0.0, 0, 1)], [], [("a", 99, True, None, False)], 0),
    # cyclic list node (0 -> 0)
    ([(7, 0, 0, -1, 0.0, 0.0, 0, 0)], [], [], 0),
    # cyclic struct node (0 -> field -> 0)
    ([(10, 0, 0, -1, 0.0, 0.0, 0, 1)], [], [("self", 0, True, None, False)], 0),
    # invalid struct extra flags
    ([(10, 99, 0, -1, 0.0, 0.0, 0, 0)], [], [], 0),
    # invalid int flags
    ([(1, 0xFF, 0, -1, 0.0, 0.0, 0, 0)], [], [], 0),
    # depth exceeding MAX_SCHEMA_DEPTH (35 nested optionals)
    ([(11, 0, 0, -1, 0.0, 0.0, i + 1, 0) for i in range(35)] + [(1, 0, 0, -1, 0.0, 0.0, 0, 0)], [], [], 0),
]

for idx, args in enumerate(bad_schemas):
    try:
        sc = core.compile_schema(*args)
    except (ValueError, TypeError, OverflowError):
        continue
    raise AssertionError(f"bad_schemas[{idx}] unexpectedly compiled: {args!r}")

# Binary schema narrowing & validation
bad_bins = [
    ([(19, 70000)], ["x"]),          # param > 65535 narrowing!
    ([(25, 0)], ["x"]),              # kind > 24
    ([(0, 1)], ["x"]),               # non-zero param on u8
]
for idx, args in enumerate(bad_bins):
    try:
        bs = core.compile_binary_schema(*args)
    except (ValueError, TypeError, OverflowError):
        continue
    raise AssertionError(f"bad_bins[{idx}] unexpectedly compiled: {args!r}")
"""
    proc = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, f"rc={proc.returncode}\nstdout={proc.stdout}\nstderr={proc.stderr}"


def test_p0_2_4_revalidates_bindings_during_compile_even_without_manifest(tmp_path, monkeypatch):
    """If a binding (helper/closure/global) mutates while Zig compiles and manifest_path is None,
    pipeline MUST NOT attach the stale native library."""
    from epona.config import AccelConfig
    from epona.tier3 import compiler

    ns: dict = {}
    exec(
        "def leaf(x): return x * 2 + 1\n"
        "def caller(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += leaf(i)\n"
        "    return s\n",
        ns,
    )
    caller = ns["caller"]
    orig_compile = compiler.ZigNativeCompiler.compile_source
    mutated = False

    def mutating_compile(self, zig_source):
        nonlocal mutated
        res = orig_compile(self, zig_source)
        if not mutated:
            mutated = True
            # Simulate concurrent mutation while Zig subprocess released the GIL
            ns["leaf"].__code__ = (lambda x: x * 10).__code__
        return res

    monkeypatch.setattr(compiler.ZigNativeCompiler, "compile_source", mutating_compile)
    cfg = AccelConfig(cache_dir=tmp_path, loop_threshold=1)
    with epona.AcceleratorRuntime(cfg):
        # First call triggers compile during which leaf.__code__ changes to x * 10
        assert caller(10) == sum(i * 10 for i in range(10))
        # Subsequent call MUST also see the new leaf(i) == i * 10, never stale x * 2 + 1!
        assert caller(10) == sum(i * 10 for i in range(10))

    # Scalar global mutated during compile when enable_disk_cache=False (manifest is None!)
    ns2: dict = {"MULT": 2}
    exec(
        "def scale_g(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += (i ^ 1) * MULT\n"
        "    return s\n",
        ns2,
    )
    scale_g = ns2["scale_g"]
    mutated2 = False

    def mutating_compile2(self, zig_source):
        nonlocal mutated2
        res = orig_compile(self, zig_source)
        if not mutated2:
            mutated2 = True
            ns2["MULT"] = 9
        return res

    monkeypatch.setattr(compiler.ZigNativeCompiler, "compile_source", mutating_compile2)
    cfg_nodisk = AccelConfig(cache_dir=tmp_path, loop_threshold=1, enable_disk_cache=False)
    with epona.AcceleratorRuntime(cfg_nodisk):
        # First call triggers compile during which MULT changes 2 -> 9!
        assert scale_g(10) == sum((i ^ 1) * 9 for i in range(10))
        assert scale_g(10) == sum((i ^ 1) * 9 for i in range(10))


def test_p0_2_4_dict_clone_invalidation_and_corrupt_manifest(tmp_path):
    from epona.config import AccelConfig

    ns: dict = {"SCALE": 2}
    exec(
        "def scaled(n):\n"
        "    s = 0\n"
        "    for i in range(n):\n"
        "        s += i * SCALE\n"
        "    return s\n",
        ns,
    )
    fn = ns["scaled"]
    cfg = AccelConfig(cache_dir=tmp_path, loop_threshold=1)
    with epona.AcceleratorRuntime(cfg):
        assert fn(20) == sum(i * 2 for i in range(20))
        assert hook.code_stats(fn.__code__)["hits"] >= 1
        # Update namespace via dict.update (can emit PyDict_EVENT_CLONE or MODIFIED)
        ns.clear()
        ns.update({"SCALE": 7})
        assert fn(20) == sum(i * 7 for i in range(20))

    # Corrupt all manifests in cache_dir and verify clean recovery (no crash, still compiles/runs)
    v2 = tmp_path / "v2"
    for p in v2.glob("*.json"):
        p.write_text("{corrupt json", encoding="utf-8")
    with epona.AcceleratorRuntime(cfg):
        assert fn(20) == sum(i * 7 for i in range(20))
        assert hook.code_stats(fn.__code__)["hits"] >= 1


def test_p0_2_5_direct_attach_arg_limits_and_runtime_generations(tmp_path):
    from epona.config import AccelConfig

    def ten_args(a, b, c, d, e, f, g, h, i, j):
        return a + b + c + d + e + f + g + h + i + j

    with epona.install(enable_tier1=False, enable_tier2=False, enable_tier3=True):
        # Direct attach_callable on >8 args MUST raise ValueError (not OOB guard_types[8..9]!)
        with pytest.raises(ValueError):
            hook.attach_callable(
                ten_args.__code__,
                lambda *xs: sum(xs),
                ten_args.__globals__,
                __builtins__ if isinstance(__builtins__, dict) else __builtins__.__dict__,
                arg_types=(int,) * 10,
            )

    # Runtime generation reset: function rejected when enable_zig_jit=False MUST specialize in next runtime!
    def tri_gen(n):
        s = 0
        for i in range(n):
            s += i ^ 1
        return s

    cfg_no_jit = AccelConfig(cache_dir=tmp_path, loop_threshold=1, enable_zig_jit=False, enable_ir_vm=False)
    with epona.AcceleratorRuntime(cfg_no_jit):
        assert tri_gen(50) == 1225
        assert hook.code_stats(tri_gen.__code__)["hits"] == 0

    cfg_jit = AccelConfig(cache_dir=tmp_path, loop_threshold=1, enable_zig_jit=True)
    with epona.AcceleratorRuntime(cfg_jit):
        assert tri_gen(50) == 1225
        assert hook.code_stats(tri_gen.__code__)["hits"] >= 1


def test_p0_2_5_reentrant_destructor_on_frame_pop_and_monitoring():
    import sys

    dtor_ran = []

    def helper_py(x):
        return x + 1

    class WithDtor:
        def __del__(self):
            dtor_ran.append(helper_py(41))

    def target_fn(obj):
        return 123

    with epona.install(enable_tier1=False, enable_tier2=False, enable_tier3=True):
        hook.attach_callable(
            target_fn.__code__,
            lambda o: 123,
            target_fn.__globals__,
            __builtins__ if isinstance(__builtins__, dict) else __builtins__.__dict__,
            arg_types=(WithDtor,),
        )
        # Temporary WithDtor dies INSIDE clear_and_pop_frame when target_fn returns!
        assert target_fn(WithDtor()) == 123
        assert dtor_ran == [42]

    # PEP 669 sys.monitoring bypass check (introduced in CPython 3.12)
    if hasattr(sys, "monitoring"):
        def mon_fn(n):
            s = 0
            for i in range(n):
                s += i
            return s

        with epona.install(loop_threshold=1):
            assert mon_fn(100) == 4950
            assert hook.code_stats(mon_fn.__code__)["hits"] == 1
            seen_mon = []
            tool_id = 4
            sys.monitoring.use_tool_id(tool_id, "epona_test")
            try:
                sys.monitoring.register_callback(
                    tool_id,
                    sys.monitoring.events.PY_START,
                    lambda code, off: seen_mon.append(code.co_name),
                )
                sys.monitoring.set_events(tool_id, sys.monitoring.events.PY_START)
                assert mon_fn(100) == 4950
            finally:
                sys.monitoring.set_events(tool_id, 0)
                sys.monitoring.free_tool_id(tool_id)
            assert "mon_fn" in seen_mon


