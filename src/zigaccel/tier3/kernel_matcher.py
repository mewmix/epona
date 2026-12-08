"""Zero-compile-time IR pattern matcher binding common hot functions to precompiled Zig kernels."""

from __future__ import annotations

from typing import Any, Callable

from zigaccel.native_loader import CORE_AVAILABLE, core
from zigaccel.tier3.ir import IRFunction
from zigaccel.tier3.types import TypeKind


def match_precompiled_kernel(ir: IRFunction) -> tuple[str, Callable[..., Any]] | None:
    """Check if an IRFunction matches a precompiled `_zigaccel_core.abi3.so` kernel.

    When matched, specialization happens in <0.1 ms with zero Zig compiler invocation.
    """
    if not CORE_AVAILABLE:
        return None

    # Pattern 1: direct `def f(xs): return sum(xs)` on list[i64] or list[f64]
    if len(ir.params) == 1 and ir.params[0].ty in (TypeKind.LIST_I64, TypeKind.LIST_F64):
        if len(ir.blocks) == 1:
            blk = ir.blocks[ir.entry_block]
            ops = [ins.op for ins in blk.insts]
            if ops == ["load_slot", "seq_sum_i64"] or ops == ["load_slot", "seq_sum_f64"]:
                if blk.term and blk.term.op == "return":
                    return ("core.try_sum_list", core.try_sum_list)

    # Pattern 2: `def f(xs): s = 0; for x in xs: s += x; return s`
    if len(ir.params) == 1 and ir.params[0].ty in (TypeKind.LIST_I64, TypeKind.LIST_F64):
        if ir.return_type in (TypeKind.I64, TypeKind.F64):
            all_ops = [ins.op for b in ir.blocks.values() for ins in b.insts]
            if (
                all_ops.count("seq_has_next") == 1
                and all_ops.count("seq_next") == 1
                and (all_ops.count("i64_add") == 1 or all_ops.count("f64_add") == 1)
                and not any(
                    op.startswith(("i64_mul", "f64_mul", "i64_sub", "f64_sub", "i64_div", "f64_div",
                                   "i64_lt", "i64_gt", "f64_lt", "f64_gt", "math_", "list_append"))
                    for op in all_ops
                )
            ):
                # Check accumulator was initialized to 0 / 0.0 and param slot is iterated
                entry = ir.blocks[ir.entry_block]
                zero_init = any(
                    ins.op in ("const_i64", "const_f64") and ins.args == (0,) or ins.args == (0.0,)
                    for ins in entry.insts
                )
                if zero_init and ir.params[0].ty == TypeKind.LIST_I64 and ir.return_type == TypeKind.I64:
                    return ("core.try_sum_list", core.try_sum_list)
                if zero_init and ir.params[0].ty == TypeKind.LIST_F64 and ir.return_type == TypeKind.F64:
                    return ("core.try_sum_list", core.try_sum_list)

    # Pattern 3: `def dot(xs, ys): s = 0; for a, b in zip(xs, ys): s += a * b; return s`
    if len(ir.params) == 2 and ir.params[0].ty in (TypeKind.LIST_I64, TypeKind.LIST_F64) and ir.params[1].ty == ir.params[0].ty:
        all_ops = [ins.op for b in ir.blocks.values() for ins in b.insts]
        if (
            all_ops.count("zip_next_0") == 1
            and all_ops.count("zip_next_1") == 1
            and (all_ops.count("i64_mul") == 1 or all_ops.count("f64_mul") == 1)
            and (all_ops.count("i64_add") == 1 or all_ops.count("f64_add") == 1)
            and len(ir.blocks) <= 4
        ):
            return ("core.try_dot_list", core.try_dot_list)

    return None
