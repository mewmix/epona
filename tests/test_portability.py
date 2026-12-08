"""CPython 3.11-3.15 portability, bytecode frontend, stack-merge, and cache-isolation tests."""

from __future__ import annotations

import json
import sys
import sysconfig
from pathlib import Path

import pytest

import epona
from epona.config import AccelConfig
from epona.native_loader import CORE_AVAILABLE, HOOK_AVAILABLE, hook
from epona.tier3.bytecode_frontend import (
    BYTECODE_FRONTEND_FINGERPRINT,
    CALL_NULL_BEFORE_CALLABLE,
    END_FOR_POPS,
    FOR_ITER_POPS_ON_EXIT,
    INLINE_CACHES,
    ITER_STACK_SLOTS,
    POP_ITER_POPS,
    normalize_bytecode,
)
from epona.tier3.compiler import ZigNativeCompiler, _shared_lib_ext
from epona.tier3.lifter import lift_code_to_ir
from epona.tier3.types import TypeKind


def test_bytecode_frontend_metadata_matches_interpreter():
    minor = sys.version_info[:2]
    assert f"py{minor[0]}.{minor[1]}" in BYTECODE_FRONTEND_FINGERPRINT
    assert len(INLINE_CACHES) == 256
    assert CALL_NULL_BEFORE_CALLABLE == (minor < (3, 13))
    if minor == (3, 11):
        assert ITER_STACK_SLOTS == 1
        assert FOR_ITER_POPS_ON_EXIT is True
        assert END_FOR_POPS == 0
        assert POP_ITER_POPS == 0
    elif minor == (3, 12):
        assert ITER_STACK_SLOTS == 1
        assert FOR_ITER_POPS_ON_EXIT is False
        assert END_FOR_POPS == 2
        assert POP_ITER_POPS == 0
    elif minor == (3, 13):
        assert ITER_STACK_SLOTS == 1
        assert FOR_ITER_POPS_ON_EXIT is False
        assert END_FOR_POPS == 1
        assert POP_ITER_POPS == 0
    elif minor == (3, 14):
        assert ITER_STACK_SLOTS == 1
        assert FOR_ITER_POPS_ON_EXIT is False
        assert END_FOR_POPS == 1
        assert POP_ITER_POPS == 1
    elif minor == (3, 15):
        assert ITER_STACK_SLOTS == 2
        assert FOR_ITER_POPS_ON_EXIT is False
        assert END_FOR_POPS == 1
        assert POP_ITER_POPS == 2


def test_version_specific_bytecode_normalization_and_stack_merges():
    """Exercise ternary stack merges, LOAD_COMMON_CONSTANT, TO_BOOL, break/continue, and superinstructions."""
    import math

    def ternary_ret(x):
        return 1 if x else 0

    def ternary_expr(x):
        return (10 if x > 0 else 20) + 5

    def bool_logic(a, b):
        if a and not b:
            return -1
        return 1

    def loop_break(xs):
        total = 0
        for x in xs:
            if x < 0:
                break
            if x == 0:
                continue
            total += x
        return total

    def method_and_math(n):
        out = []
        for i in range(n):
            out.append(math.sin(float(i)))
        return out

    # Lift every function cleanly on the active CPython version
    assert lift_code_to_ir(ternary_ret.__code__, (TypeKind.I64,)).return_type == TypeKind.I64
    assert lift_code_to_ir(ternary_expr.__code__, (TypeKind.I64,)).return_type == TypeKind.I64
    assert lift_code_to_ir(bool_logic.__code__, (TypeKind.I64, TypeKind.I64)).return_type == TypeKind.I64
    assert lift_code_to_ir(loop_break.__code__, (TypeKind.LIST_I64,)).return_type == TypeKind.I64
    assert lift_code_to_ir(
        method_and_math.__code__,
        (TypeKind.I64,),
        f_globals=method_and_math.__globals__,
        funcobj=method_and_math,
    ).return_type == TypeKind.LIST_F64

    # Ensure no raw split/superinstruction opnames leak out of normalize_bytecode
    forbidden = {
        "LOAD_FAST_LOAD_FAST",
        "LOAD_FAST_BORROW",
        "LOAD_FAST_BORROW_LOAD_FAST_BORROW",
        "STORE_FAST_LOAD_FAST",
        "STORE_FAST_STORE_FAST",
        "LOAD_SMALL_INT",
        "LOAD_COMMON_CONSTANT",
        "LOAD_METHOD",
    }
    for fn in (ternary_ret, ternary_expr, bool_logic, loop_break, method_and_math):
        norm_ops = {ins.opname for ins in normalize_bytecode(fn.__code__)}
        assert not (norm_ops & forbidden), f"Unnormalized opcodes leaked: {norm_ops & forbidden}"


@pytest.mark.skipif(not (CORE_AVAILABLE and HOOK_AVAILABLE), reason="native extensions required")
def test_version_specific_idioms_execute_natively(tmp_path):
    """Compile and execute ternary merges, break/continue, and negative common constants natively."""
    def ternary_expr(x):
        return (10 if x > 0 else 20) + 5

    def loop_break(xs):
        total = 0
        for x in xs:
            if x < 0:
                break
            if x == 0:
                continue
            total += x
        return total

    cfg = AccelConfig(cache_dir=tmp_path / "cache", hot_threshold=2, loop_threshold=2)
    with epona.AcceleratorRuntime(cfg):
        for _ in range(5):
            assert ternary_expr(3) == 15
            assert ternary_expr(-2) == 25
            assert loop_break([1, 0, 2, 3, -1, 100]) == 6
            assert loop_break([1, 2, 3]) == 6
        assert hook.code_stats(loop_break.__code__)["hits"] > 0


def test_cross_version_cache_manifest_isolation(tmp_path):
    """Manifests from a different CPython version or frontend fingerprint MUST be rejected."""
    cfg = AccelConfig(cache_dir=tmp_path / "cache")
    compiler = ZigNativeCompiler(cfg)
    compiler._ensure_dirs()

    def sample(x):
        return x + 1

    mpath = compiler.manifest_path(sample.__code__, ("i64",), sample.__globals__, __builtins__ if isinstance(__builtins__, dict) else __builtins__.__dict__)
    assert mpath is not None

    ext = _shared_lib_ext()
    fake_art = compiler._cache_dir / f"za_deadbeef{ext}"
    fake_art.write_bytes(b"not-a-real-binary")

    valid_meta = compiler._manifest_meta()
    valid_meta.update(artifact=fake_art.name, keys=[], builtins=False, optimizations=[])

    # 1. Valid metadata for current interpreter is accepted
    mpath.write_text(json.dumps(valid_meta))
    assert compiler.read_manifest(mpath) is not None

    # 2. Mismatched CPython ABI string is strictly rejected
    bad_abi = dict(valid_meta)
    bad_abi["abi"] = "cpython-399:cpython-399-x86_64-linux-gnu:(3, 99, 0)"
    mpath.write_text(json.dumps(bad_abi))
    assert compiler.read_manifest(mpath) is None

    # 3. Mismatched bytecode frontend fingerprint is strictly rejected
    bad_fe = dict(valid_meta)
    bad_fe["frontend"] = "bf-v0-py3.10-iter1-ef0-pi0-cn1"
    mpath.write_text(json.dumps(bad_fe))
    assert compiler.read_manifest(mpath) is None

    # 4. Mismatched schema version is strictly rejected
    bad_schema = dict(valid_meta)
    bad_schema["schema_version"] = 2
    mpath.write_text(json.dumps(bad_schema))
    assert compiler.read_manifest(mpath) is None


@pytest.mark.skipif(not CORE_AVAILABLE, reason="abi3 core required")
def test_abi3_core_operates_independently_of_tier3():
    """Tier 1 and Tier 2 native acceleration via _epona_core.abi3 must work with Tier 3 disabled."""
    from epona.native_loader import core

    with epona.install(enable_tier1=True, enable_tier2=True, enable_tier3=False) as rt:
        res = core.try_unhex("deadbeef" * 16)
        assert res == b"\xde\xad\xbe\xef" * 16
        assert rt.stats()["tier3"]["zig_compiled"] == 0
        assert rt.stats()["tier3"]["kernel_matches"] == 0


def test_gil_disabled_check_is_explicit():
    """Ordinary GIL-enabled builds on 3.11-3.15 expose HOOK_AVAILABLE; free-threaded builds are unsupported."""
    is_free_threaded = bool(sysconfig.get_config_var("Py_GIL_DISABLED"))
    if is_free_threaded:
        assert not HOOK_AVAILABLE
    elif sys.implementation.name == "cpython" and (3, 11) <= sys.version_info[:2] < (3, 16) and CORE_AVAILABLE:
        assert HOOK_AVAILABLE


def test_windows_zig_codegen_uses_runtime_dll_resolution():
    """Windows Tier 3 Zig codegen resolves CPython symbols dynamically from python3XX.dll without .lib deps."""
    from epona.tier3.codegen import generate_zig_source
    from epona.tier3.optimizer import optimize_ir

    def scale_sum(xs, k):
        total = 0.0
        for x in xs:
            total += x * float(k)
        return total

    ir = optimize_ir(lift_code_to_ir(scale_sum.__code__, (TypeKind.LIST_F64, TypeKind.I64), scale_sum.__globals__))
    win_src = generate_zig_source(ir, target_platform="win32")
    posix_src = generate_zig_source(ir, target_platform="linux")

    expected_dll = f"python{sys.version_info[0]}{sys.version_info[1]}.dll"
    assert expected_dll in win_src
    assert 'extern "kernel32" fn GetModuleHandleA' in win_src
    assert 'extern "kernel32" fn GetProcAddress' in win_src
    assert "if (!_win.ready)" in win_src
    assert "extern var PyLong_Type" not in win_src

    assert "extern var PyLong_Type" in posix_src
    assert "GetModuleHandleA" not in posix_src
