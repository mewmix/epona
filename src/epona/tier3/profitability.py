"""Cost-utility profitability model for Tier 3 specialization admission.

Implements explicit per-call saving and break-even utility estimates:
    saving = T_python - T_dispatch - T_unbox - T_native - T_materialize - P_deopt * T_deopt
    utility = expected_remaining_calls * saving - T_compile - T_attach

Uses distinct admission policies for:
  - "kernel": zero-compile precompiled `_epona_core` kernels (T_compile = 0)
  - "warm":   warm manifest / cached `.so` attachment (T_compile = 0, T_attach ~ 0.3 ms)
  - "cold":   cold Zig compilation (T_compile ~ 210 ms warm toolchain)
"""

from __future__ import annotations

from epona.tier3.ir import IRFunction
from epona.tier3.types import TypeKind

# Empirically calibrated cost constants on CPython 3.12 x86_64 (nanoseconds)
_T_DISPATCH_NS = 46.0
_T_SCALAR_UNBOX_NS = 5.0
_T_SEQ_DENSE_PER_ELEM_NS = 2.8
_T_SEQ_STREAM_OVERHEAD_NS = 12.0
_T_MATERIALIZE_SCALAR_NS = 10.0
_T_MATERIALIZE_ELEMENT_NS = 12.0
_T_NATIVE_LIST_ALLOC_NS = 32.0
_T_DEPENDENCY_GUARD_NS = 4.0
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
        "expected_calls",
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
        expected_calls: int,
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
        self.expected_calls = expected_calls
        self.reason = reason


def _analyze_ir_work(ir: IRFunction, sample_args: tuple[Any, ...]) -> tuple[bool, bool, int, int, int, int, int]:
    """Return loop flags, operation counts, allocation sites and estimated trips."""
    has_loop = bool(ir.has_loop)
    is_recursive = bool(ir.is_recursive)
    arith_ops = 0
    math_ops = 0
    subscr_ops = 0
    allocations = 0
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
            if op in ("list_alloc_fill", "list_new", "list_repeat", "list_range", "list_copy"):
                allocations += 1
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

    return has_loop, is_recursive, arith_ops, math_ops, subscr_ops, allocations, est_trips


def evaluate_profitability(
    ir: IRFunction,
    sample_args: tuple[Any, ...],
    *,
    path: str,  # "kernel" | "warm" | "cold"
    call_count: int = 16,
    hot_threshold: int = 16,
    prefix_constants: int | None = None,
) -> ProfitabilityDecision:
    """Decide whether specializing `ir` on `path` has positive expected net utility."""
    has_loop, is_recursive, arith_ops, math_ops, subscr_ops, allocations, est_trips = _analyze_ir_work(ir, sample_args)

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
    t_native = per_iter_native * est_trips + allocations * _T_NATIVE_LIST_ALLOC_NS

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
    if ir.return_type in (TypeKind.LIST_I64, TypeKind.LIST_F64):
        t_materialize += est_trips * _T_MATERIALIZE_ELEMENT_NS
    elif ir.return_tuple_types:
        t_materialize += len(ir.return_tuple_types) * _T_MATERIALIZE_ELEMENT_NS
    guard_cost = len(ir.dependencies) * _T_DEPENDENCY_GUARD_NS + _P_DEOPT_BASE * _T_DEOPT_NS
    saving_ns = t_python - _T_DISPATCH_NS - t_unbox - t_native - t_materialize - guard_cost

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

    if prefix_constants is not None:
        # 3.12 compiler-free prefix sweep and water-density capture. Arithmetic
        # already specialized by CPython costs less than generic Python ops.
        # Account for VM dispatch, constants, frame transfer and local boxing.
        saving_ns = (7.0 - 3.5) * arith_ops - 2.0 * prefix_constants - 55.0 - t_unbox
        saving_ns -= 6.0 * len(ir.return_tuple_types) + guard_cost
        t_attach = 300_000.0 + 30_000.0 * arith_ops
    utility_ns = expected_calls * saving_ns - t_compile - t_attach

    reason = ""
    if prefix_constants is not None and utility_ns <= 0:
        reason = f"prefix preparation exceeds expected savings ({utility_ns:.0f} ns)"
    elif saving_ns <= 0.0:
        reason = (f"negative per-call saving ({saving_ns:.1f} ns/call; "
                  f"ops={arith_ops}, math={math_ops}, loop={has_loop})")
    elif not (path in ("kernel", "warm") or has_loop or is_recursive or math_ops >= 2
              or (arith_ops >= 6 and saving_ns >= 60.0) or utility_ns > 0.0):
        # Preserve the cold JIT admission policy for loops and substantial regions.
        reason = (f"cold compile utility {utility_ns/1e6:.2f} ms <= 0 "
                  f"(saving={saving_ns:.1f} ns/call, ops={arith_ops}, math={math_ops})")

    return ProfitabilityDecision(
        admit=not reason,
        path=path,
        saving_ns=saving_ns,
        utility_ns=utility_ns,
        has_loop=has_loop,
        is_recursive=is_recursive,
        arith_ops=arith_ops,
        math_ops=math_ops,
        expected_calls=expected_calls,
        reason=reason,
    )


def record_skip_index(ir: IRFunction) -> int:
    """Find a projected column whose zero value skips the rest of a row.

    This is only a cost hint. A misprediction changes the chosen backend,
    never the data or the predicate evaluated by the VM.
    """
    if len(ir.record_keys) < 2:
        return -1
    for header in ir.blocks.values():
        columns = {i.dst: i.attrs["offset"] // 4 for i in header.insts if i.op == "record_field"}
        if not columns or header.term.op != "branch":
            continue
        body = ir.blocks[header.term.targets[0]]
        if body.term.op != "branch" or header.id not in body.term.targets:
            continue
        slots = {}
        zero = set()
        for i in body.insts:
            if i.op == "store_slot":
                slots[i.args[0]] = columns.get(i.args[1])
            elif i.op == "load_slot":
                columns[i.dst] = slots.get(i.args[0])
            elif i.op == "const_i64" and i.args[0] == 0:
                zero.add(i.dst)
            elif i.dst == body.term.cond_reg:
                if i.op == "i64_to_bool":
                    col, truth = columns.get(i.args[0]), False
                elif i.op in ("i64_lt", "i64_gt", "i64_ne", "i64_le", "i64_ge", "i64_eq"):
                    a, b = i.args
                    col = columns.get(a) if b in zero else columns.get(b) if a in zero else None
                    truth = i.op in ("i64_le", "i64_ge", "i64_eq")
                else:
                    break
                if col is not None and body.term.targets[0 if truth else 1] == header.id:
                    return col
    return -1
