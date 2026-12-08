"""Cost-utility profitability model for Tier 3 specialization admission.

Implements explicit per-call saving and break-even utility estimates:
    saving = T_python - T_dispatch - T_unbox - T_native - T_materialize - P_deopt * T_deopt
    utility = expected_remaining_calls * saving - T_compile - T_attach

Uses distinct admission policies for:
  - "kernel": zero-compile precompiled `_zigaccel_core` kernels (T_compile = 0)
  - "warm":   warm manifest / cached `.so` attachment (T_compile = 0, T_attach ~ 0.3 ms)
  - "cold":   cold Zig compilation (T_compile ~ 210 ms warm toolchain)
"""

from __future__ import annotations

from typing import Any

from zigaccel.tier3.ir import IRFunction
from zigaccel.tier3.types import TypeKind

# Empirically calibrated cost constants on CPython 3.12 x86_64 (nanoseconds)
_T_DISPATCH_NS = 46.0
_T_SCALAR_UNBOX_NS = 5.0
_T_SEQ_DENSE_PER_ELEM_NS = 2.8
_T_SEQ_STREAM_OVERHEAD_NS = 12.0
_T_MATERIALIZE_SCALAR_NS = 10.0
_T_DEOPT_NS = 120.0
_P_DEOPT_BASE = 0.01

_T_PY_ARITH_NS = 22.0
_T_PY_MATH_NS = 68.0
_T_PY_SUBSCR_NS = 28.0
_T_PY_LOOP_STEP_NS = 34.0
_T_PY_CALL_SELF_NS = 160.0

_T_NATIVE_ARITH_NS = 1.5
_T_NATIVE_MATH_NS = 12.0
_T_NATIVE_SUBSCR_NS = 2.0
_T_NATIVE_LOOP_STEP_NS = 2.0

_T_ATTACH_KERNEL_NS = 50_000.0     # 0.05 ms
_T_ATTACH_WARM_NS = 300_000.0      # 0.30 ms
_T_COMPILE_COLD_NS = 210_000_000.0 # 210 ms (warm Zig toolchain)


class ProfitabilityDecision:
    __slots__ = (
        "admit",
        "path",
        "saving_ns",
        "utility_ns",
        "has_loop",
        "is_recursive",
        "arith_ops",
        "math_ops",
        "reason",
    )

    def __init__(
        self,
        *,
        admit: bool,
        path: str,
        saving_ns: float,
        utility_ns: float,
        has_loop: bool,
        is_recursive: bool,
        arith_ops: int,
        math_ops: int,
        reason: str = "",
    ) -> None:
        self.admit = admit
        self.path = path
        self.saving_ns = saving_ns
        self.utility_ns = utility_ns
        self.has_loop = has_loop
        self.is_recursive = is_recursive
        self.arith_ops = arith_ops
        self.math_ops = math_ops
        self.reason = reason


def _analyze_ir_work(ir: IRFunction, sample_args: tuple[Any, ...]) -> tuple[bool, bool, int, int, int, int]:
    """Return (has_loop, is_recursive, arith_ops, math_ops, subscr_ops, est_trips)."""
    has_loop = bool(ir.has_loop)
    is_recursive = bool(ir.is_recursive)
    arith_ops = 0
    math_ops = 0
    subscr_ops = 0
    block_ids = sorted(ir.blocks)
    block_order = {bid: idx for idx, bid in enumerate(block_ids)}

    for idx, bid in enumerate(block_ids):
        blk = ir.blocks[bid]
        term = blk.term
        if term is not None:
            for tgt in term.targets:
                if block_order.get(tgt, idx + 1) <= idx:
                    has_loop = True
        for ins in blk.insts:
            op = ins.op
            if op == "call_self":
                is_recursive = True
            elif op.startswith("math_"):
                math_ops += 1
            elif op in ("seq_sum_i64", "seq_sum_f64", "list_alloc_fill"):
                has_loop = True
            elif op in ("seq_get", "list_get", "list_set", "list_append"):
                subscr_ops += 1
            elif op not in ("const_i64", "const_f64", "const_bool", "const_none", "load_slot", "store_slot"):
                arith_ops += 1

    max_seq_len = 0
    max_int_arg = 0
    for arg, param in zip(sample_args, ir.params):
        ty = param.ty
        if ty in (TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64,
                  TypeKind.BYTES, TypeKind.BYTEARRAY, TypeKind.STR):
            try:
                ln = len(arg)
                if ln > max_seq_len:
                    max_seq_len = ln
            except TypeError:
                pass
        elif ty == TypeKind.I64 and isinstance(arg, int) and not isinstance(arg, bool) and arg > 0:
            if arg > max_int_arg:
                max_int_arg = arg

    if has_loop:
        if max_seq_len > 0:
            est_trips = max_seq_len
        elif max_int_arg > 0:
            est_trips = min(max_int_arg, 10_000)
        else:
            est_trips = 32
    elif is_recursive:
        est_trips = min(max(max_int_arg, 8), 512)
    else:
        est_trips = 1

    return has_loop, is_recursive, arith_ops, math_ops, subscr_ops, est_trips


def evaluate_profitability(
    ir: IRFunction,
    sample_args: tuple[Any, ...],
    *,
    path: str,  # "kernel" | "warm" | "cold"
    call_count: int = 16,
    hot_threshold: int = 16,
) -> ProfitabilityDecision:
    """Decide whether specializing `ir` on `path` has positive expected net utility."""
    has_loop, is_recursive, arith_ops, math_ops, subscr_ops, est_trips = _analyze_ir_work(ir, sample_args)

    # Estimate per-call Python work vs native work + boundary costs
    per_iter_py = (
        arith_ops * _T_PY_ARITH_NS
        + math_ops * _T_PY_MATH_NS
        + subscr_ops * _T_PY_SUBSCR_NS
        + (_T_PY_LOOP_STEP_NS if has_loop else 0.0)
        + (_T_PY_CALL_SELF_NS if is_recursive else 0.0)
    )
    per_iter_native = (
        arith_ops * _T_NATIVE_ARITH_NS
        + math_ops * _T_NATIVE_MATH_NS
        + subscr_ops * _T_NATIVE_SUBSCR_NS
        + (_T_NATIVE_LOOP_STEP_NS if has_loop else 0.0)
    )

    t_python = per_iter_py * est_trips
    t_native = per_iter_native * est_trips

    # Unboxing overhead: dense lists/tuples scale with len unless streamed
    t_unbox = 0.0
    for arg, param in zip(sample_args, ir.params):
        ty = param.ty
        if ty in (TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64):
            if ir.stream_inputs or path == "kernel":
                t_unbox += _T_SEQ_STREAM_OVERHEAD_NS
            else:
                ln = len(arg) if hasattr(arg, "__len__") else 16
                t_unbox += _T_SEQ_STREAM_OVERHEAD_NS + ln * _T_SEQ_DENSE_PER_ELEM_NS
        else:
            t_unbox += _T_SCALAR_UNBOX_NS

    t_materialize = _T_MATERIALIZE_SCALAR_NS
    saving_ns = t_python - _T_DISPATCH_NS - t_unbox - t_native - t_materialize - (_P_DEOPT_BASE * _T_DEOPT_NS)

    # Expected remaining calls: scale heuristically with observed frequency & work complexity
    expected_calls = max(call_count * 64, 512) if (has_loop or is_recursive or math_ops >= 2) else max(call_count * 32, 256)

    if path == "kernel":
        t_compile = 0.0
        t_attach = _T_ATTACH_KERNEL_NS
    elif path == "warm":
        t_compile = 0.0
        t_attach = _T_ATTACH_WARM_NS
    else:
        t_compile = _T_COMPILE_COLD_NS
        t_attach = _T_ATTACH_WARM_NS

    utility_ns = expected_calls * saving_ns - t_compile - t_attach

    # Admission rules:
    # 1. Never admit a region whose estimated per-call native saving is <= 0 (net slowdown even at infinite calls!)
    if saving_ns <= 0.0:
        return ProfitabilityDecision(
            admit=False,
            path=path,
            saving_ns=saving_ns,
            utility_ns=utility_ns,
            has_loop=has_loop,
            is_recursive=is_recursive,
            arith_ops=arith_ops,
            math_ops=math_ops,
            reason=f"negative per-call saving ({saving_ns:.1f} ns/call; ops={arith_ops}, math={math_ops}, loop={has_loop})",
        )

    # 2. Precompiled kernels & warm cache hits only need positive per-call saving.
    if path in ("kernel", "warm"):
        return ProfitabilityDecision(
            admit=True,
            path=path,
            saving_ns=saving_ns,
            utility_ns=utility_ns,
            has_loop=has_loop,
            is_recursive=is_recursive,
            arith_ops=arith_ops,
            math_ops=math_ops,
        )

    # 3. Cold Zig compilation (~210 ms): admit loops, recursion, substantial scalar/math regions,
    #    or when expected utility is positive. Reject tiny trivial loop-free helpers (< 4 ops & 0 math).
    if has_loop or is_recursive or math_ops >= 2 or (arith_ops >= 6 and saving_ns >= 60.0) or utility_ns > 0.0:
        return ProfitabilityDecision(
            admit=True,
            path=path,
            saving_ns=saving_ns,
            utility_ns=utility_ns,
            has_loop=has_loop,
            is_recursive=is_recursive,
            arith_ops=arith_ops,
            math_ops=math_ops,
        )

    return ProfitabilityDecision(
        admit=False,
        path=path,
        saving_ns=saving_ns,
        utility_ns=utility_ns,
        has_loop=has_loop,
        is_recursive=is_recursive,
        arith_ops=arith_ops,
        math_ops=math_ops,
        reason=f"cold compile utility {utility_ns/1e6:.2f} ms <= 0 (saving={saving_ns:.1f} ns/call, ops={arith_ops}, math={math_ops})",
    )
