"""Match only complete, verified IR shapes to zero-compilation native kernels."""
from __future__ import annotations

from zigaccel.native_loader import CORE_AVAILABLE, core
from zigaccel.tier3.types import TypeKind


def match_precompiled_kernel(ir):
    if not CORE_AVAILABLE or len(ir.params) != 1 or len(ir.blocks) != 1:
        return None
    block = ir.blocks[ir.entry_block]
    param = ir.params[0]
    if param.ty != TypeKind.LIST_I64 or len(block.insts) != 2:
        return None
    load, reduce = block.insts
    term = block.term
    if (load.op == "load_slot" and load.args == (param.slot_id,)
            and reduce.op == "seq_sum_i64" and reduce.args == (load.dst,)
            and term and term.op == "return" and term.ret_reg == reduce.dst
            and term.ret_ty == TypeKind.I64):
        return ("core.try_sum_list", core.try_sum_list)
    return None
