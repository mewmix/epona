"""Exact structural IR matcher for zero-compilation precompiled `_epona_core` kernels.

Every matcher validates the ENTIRE reachable CFG, every instruction, every slot,
and all overflow, comparison, empty-sequence, NaN, and dependency contracts.
Never matches partial subsequences, function names, or package names.
"""

from __future__ import annotations

import functools

from epona.native_loader import CORE_AVAILABLE, core
from epona.tier3.ir import IRBlock, IRFunction, IRInst
from epona.tier3.types import TypeKind

_CMP_OP_CODE = {
    "gt": 1,
    "ge": 2,
    "lt": 3,
    "le": 4,
    "eq": 5,
    "ne": 6,
}

_CMP_FLIP = {
    "gt": "lt",
    "ge": "le",
    "lt": "gt",
    "le": "ge",
    "eq": "eq",
    "ne": "ne",
}


def _collect_reachable(ir: IRFunction) -> set[int]:
    seen: set[int] = set()
    stack = [ir.entry_block]
    while stack:
        bid = stack.pop()
        if bid in seen or bid not in ir.blocks:
            continue
        seen.add(bid)
        blk = ir.blocks[bid]
        if blk.term is not None:
            for tgt in blk.term.targets:
                if tgt not in seen:
                    stack.append(tgt)
    return seen


def _reg_map(blk: IRBlock) -> dict[int, IRInst]:
    return {ins.dst: ins for ins in blk.insts if ins.dst is not None}


def _const_i64(rmap: dict[int, IRInst], reg: int) -> int | None:
    ins = rmap.get(reg)
    if ins is not None and ins.op == "const_i64" and len(ins.args) == 1:
        return int(ins.args[0])
    return None


def _const_f64(rmap: dict[int, IRInst], reg: int) -> float | None:
    ins = rmap.get(reg)
    if ins is not None and ins.op == "const_f64" and len(ins.args) == 1:
        return float(ins.args[0])
    return None


def _loaded_slot(rmap: dict[int, IRInst], reg: int) -> int | None:
    ins = rmap.get(reg)
    if ins is not None and ins.op == "load_slot" and len(ins.args) == 1:
        return int(ins.args[0])
    return None


def _is_seq_i64(ty: TypeKind) -> bool:
    return ty in (TypeKind.LIST_I64, TypeKind.TUPLE_I64)


def _is_seq_f64(ty: TypeKind) -> bool:
    return ty in (TypeKind.LIST_F64, TypeKind.TUPLE_F64)


# An integer is a literal and a one-element tuple selects an argument.
_Operand = int | tuple[int]


def _range_operand(rmap: dict[int, IRInst], reg: int, params: dict[int, int]) -> _Operand | None:
    value = _const_i64(rmap, reg)
    if value is not None:
        return value
    slot = _loaded_slot(rmap, reg)
    if slot in params:
        return (params[slot],)
    return None


def _match_affine_term(
    rmap: dict[int, IRInst], reg: int, index_slot: int, params: dict[int, int],
) -> tuple[_Operand, _Operand, set[int]] | None:
    """Prove the input register is scale * index + bias, recording the used definitions."""
    if _loaded_slot(rmap, reg) == index_slot:
        return 1, 0, {reg}
    invariant = _range_operand(rmap, reg, params)
    if invariant is not None:
        return 0, invariant, {reg}
    inst = rmap.get(reg)
    if inst is None or inst.op not in ("i64_mul", "i64_add") or len(inst.args) != 2:
        return None
    lhs, rhs = inst.args
    for value, constant in ((lhs, rhs), (rhs, lhs)):
        scalar = _range_operand(rmap, constant, params)
        if scalar is None:
            continue
        if inst.op == "i64_mul" and _loaded_slot(rmap, value) == index_slot:
            return scalar, 0, {reg, value, constant}
        if inst.op == "i64_add":
            value_inst = rmap.get(value)
            if _loaded_slot(rmap, value) == index_slot:
                return 1, scalar, {reg, value, constant}
            if value_inst is not None and value_inst.op == "i64_mul":
                factor = _match_affine_term(rmap, value, index_slot, params)
                if factor is not None:
                    return factor[0], scalar, factor[2] | {reg, constant}
    return None


def _match_affine_range_sum(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """Recognize a complete, pure integer range reduction over invariant operands."""
    if (
        len(reachable) != 4
        or ir.return_type != TypeKind.I64
        or not ir.uses_builtins
        or "range" not in ir.watched_globals
        or ir.inlined_calls
        or any(param.ty != TypeKind.I64 for param in ir.params)
        or not hasattr(core, "_try_affine_range_sum")
    ):
        return None
    params = {param.slot_id: index for index, param in enumerate(ir.params)}
    entry = ir.blocks[ir.entry_block]
    if entry.term is None or entry.term.op != "jump" or len(entry.term.targets) != 1:
        return None
    head = ir.blocks[entry.term.targets[0]]
    if (head.term is None or head.term.op != "branch" or len(head.term.targets) != 2
            or len(head.insts) != 2):
        return None
    body, end = (ir.blocks[target] for target in head.term.targets)
    if {entry.id, head.id, body.id, end.id} != reachable:
        return None
    if (
        end.term is None or end.term.op != "return" or len(end.insts) != 1
        or end.insts[0].op != "load_slot" or end.term.ret_reg != end.insts[0].dst
        or end.term.ret_ty != TypeKind.I64
    ):
        return None
    acc_slot, = end.insts[0].args

    if not entry.insts or entry.insts[-1].op != "range_init":
        return None
    idx_slot, stop_slot, step_slot, start_reg, stop_reg, step_reg = entry.insts[-1].args
    has_next, next_value = head.insts
    if (
        has_next.op != "range_has_next" or has_next.args != (idx_slot, stop_slot, step_slot)
        or head.term.cond_reg != has_next.dst
        or next_value.op != "range_next" or next_value.args != (idx_slot, step_slot)
    ):
        return None

    setup = _reg_map(entry)
    initializers = [inst for inst in entry.insts[:-1] if inst.dst is None]
    if len(initializers) != 1 or initializers[0].op != "store_slot":
        return None
    seed_slot, seed_reg = initializers[0].args
    if seed_slot != acc_slot or set(setup) != {start_reg, stop_reg, step_reg, seed_reg}:
        return None
    start, stop, step, seed = (_range_operand(setup, reg, params)
                               for reg in (start_reg, stop_reg, step_reg, seed_reg))
    if None in (start, stop, step, seed):
        return None

    if body.term is None or body.term.op != "jump" or body.term.targets != (head.id,):
        return None
    if not 4 <= len(body.insts) <= 12:
        return None
    store_index, *expr, store_acc = body.insts
    if store_index.op != "store_slot" or store_acc.op != "store_slot":
        return None
    index_slot, index_reg = store_index.args
    update_slot, update_reg = store_acc.args
    if (
        index_reg != next_value.dst or update_slot != acc_slot
        or index_slot == acc_slot or index_slot in params or acc_slot in params
        or any(inst.dst is None for inst in expr)
    ):
        return None
    rmap = _reg_map(body)
    update = rmap.get(update_reg)
    if update is None or update.op != "i64_add" or len(update.args) != 2:
        return None
    old_acc, term = update.args
    if _loaded_slot(rmap, old_acc) != acc_slot:
        old_acc, term = term, old_acc
    if _loaded_slot(rmap, old_acc) != acc_slot:
        return None
    division = rmap.get(term)
    divisor = None
    floor_regs = set()
    if division is not None and division.op == "i64_floordiv":
        numerator, denominator = division.args
        divisor = _range_operand(rmap, denominator, params)
        if divisor is None:
            return None
        floor_regs.update((term, denominator))
        term = numerator
    affine = _match_affine_term(rmap, term, index_slot, params)
    if affine is None:
        return None
    scale, bias, used = affine
    if set(rmap) != used | floor_regs | {old_acc, update_reg}:
        return None

    plan = (start, stop, step, scale, bias, seed)
    if divisor is not None:
        full_plan = (*plan, divisor)
        if hasattr(core, "make_affine_kernel"):
            capsule = core.make_affine_kernel(full_plan)
            if capsule is not None:
                return "core.direct.affine_floor_sum", capsule
        return "core.affine_floor_sum", functools.partial(core._try_affine_range_sum, full_plan)
    if len(params) == 1 and plan == (0, (0,), 1, 1, 0, 0):
        capsule = core.get_direct_kernel("range_sum_0")
        if capsule is not None:
            return "core.direct.range_sum_0", capsule
    if hasattr(core, "make_affine_kernel"):
        capsule = core.make_affine_kernel(plan)
        if capsule is not None:
            return "core.direct.affine_range_sum", capsule
    return "core.affine_range_sum", functools.partial(core._try_affine_range_sum, plan)


def _match_builtin_sum_i64(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """`return sum(xs)` over list[i64] or tuple[i64]."""
    if len(ir.params) != 1 or len(reachable) != 1:
        return None
    blk = ir.blocks[ir.entry_block]
    param = ir.params[0]
    if not _is_seq_i64(param.ty) or len(blk.insts) != 2:
        return None
    load, reduce = blk.insts
    term = blk.term
    if (
        load.op == "load_slot"
        and load.args == (param.slot_id,)
        and reduce.op == "seq_sum_i64"
        and reduce.args == (load.dst,)
        and term is not None
        and term.op == "return"
        and term.ret_reg == reduce.dst
        and term.ret_ty == TypeKind.I64
    ):
        cap = core.get_direct_kernel("sum_i64_seq_0")
        if cap is not None:
            return ("core.direct.sum_i64_seq_0", cap)
        return ("core.try_sum_list", core.try_sum_list)
    return None


def _parse_single_seq_entry(
    ir: IRFunction,
    entry_blk: IRBlock,
    seq_slot: int,
    seq_ty: TypeKind,
) -> tuple[int, int, int, int, dict[int, tuple[str, Any]], int | None] | None:
    """Parse canonical single-sequence iterator setup in entry block.

    Returns `(loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot)` if every single
    instruction in `entry_blk` is accounted for cleanly, else None.
    """
    term = entry_blk.term
    if term is None or term.op != "jump" or len(term.targets) != 1:
        return None
    rmap = _reg_map(entry_blk)
    seq_reg: int | None = None
    len_reg: int | None = None
    idx_slot: int | None = None
    len_slot: int | None = None
    enum_cnt_slot: int | None = None
    init_slots: dict[int, tuple[str, Any]] = {}

    # Track stores in entry block strictly
    zero_regs: set[int] = set()
    for ins in entry_blk.insts:
        if ins.op == "const_i64":
            if ins.args == (0,):
                zero_regs.add(ins.dst)
        elif ins.op == "const_f64":
            pass
        elif ins.op == "load_slot":
            if ins.args == (seq_slot,) and seq_reg is None:
                seq_reg = ins.dst
            else:
                return None
        elif ins.op == "seq_len":
            if ins.args == (seq_reg,) and ins.attrs.get("src_ty") == seq_ty and len_reg is None:
                len_reg = ins.dst
            else:
                return None
        elif ins.op == "store_slot":
            sid, val_reg = ins.args
            if val_reg == len_reg and len_slot is None:
                len_slot = sid
            elif val_reg in zero_regs and idx_slot is None and sid not in init_slots:
                # Could be either accumulator init or iterator index; distinguish once header checked
                init_slots[sid] = ("i64", 0)
            else:
                ci = _const_i64(rmap, val_reg)
                cf = _const_f64(rmap, val_reg)
                if ci is not None:
                    init_slots[sid] = ("i64", ci)
                elif cf is not None:
                    init_slots[sid] = ("f64", cf)
                else:
                    return None
        else:
            return None

    if seq_reg is None or len_reg is None or len_slot is None:
        return None
    loop_bid = term.targets[0]
    hdr = ir.blocks.get(loop_bid)
    if hdr is None or hdr.term is None or hdr.term.op != "branch":
        return None
    # Header must start with seq_has_next(idx_slot, len_slot)
    if not hdr.insts or hdr.insts[0].op != "seq_has_next":
        return None
    h_idx_slot, h_len_slot = hdr.insts[0].args
    if h_len_slot != len_slot:
        return None
    if init_slots.get(h_idx_slot) != ("i64", 0):
        return None
    idx_slot = h_idx_slot
    del init_slots[idx_slot]

    # Check optional enum_next_cnt in header
    for ins in hdr.insts[1:]:
        if ins.op == "enum_next_cnt":
            c_slot = ins.args[0]
            if c_slot not in init_slots or init_slots[c_slot][0] != "i64":
                return None
            enum_cnt_slot = c_slot
    return loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot


def _match_sum_loop(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """`s = init; for x in xs: s += x; return s` for list/tuple of i64 or f64."""
    if len(ir.params) != 1 or len(reachable) != 4:
        return None
    param = ir.params[0]
    is_i64 = _is_seq_i64(param.ty)
    is_f64 = _is_seq_f64(param.ty)
    if not (is_i64 or is_f64):
        return None
    entry = ir.blocks[ir.entry_block]
    parsed = _parse_single_seq_entry(ir, entry, param.slot_id, param.ty)
    if parsed is None:
        return None
    loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot = parsed
    if enum_cnt_slot is not None or len(init_slots) != 1:
        return None
    (acc_slot, (acc_kind, acc_init)), = init_slots.items()
    if is_i64 and (acc_kind != "i64" or ir.return_type != TypeKind.I64):
        return None
    if is_f64 and (acc_kind != "f64" or ir.return_type != TypeKind.F64):
        return None

    hdr = ir.blocks[loop_bid]
    if len(hdr.insts) != 2:
        return None
    has_next, seq_next = hdr.insts
    if (
        has_next.op != "seq_has_next"
        or seq_next.op != "seq_next"
        or seq_next.args != (idx_slot, seq_reg)
        or seq_next.attrs.get("src_ty") != param.ty
        or hdr.term.cond_reg != has_next.dst
    ):
        return None
    body_bid, exit_bid = hdr.term.targets
    if {ir.entry_block, loop_bid, body_bid, exit_bid} != reachable:
        return None

    # Validate exit block: `return acc_slot`
    exit_blk = ir.blocks[exit_bid]
    if (
        len(exit_blk.insts) != 1
        or exit_blk.insts[0].op != "load_slot"
        or exit_blk.insts[0].args != (acc_slot,)
        or exit_blk.term is None
        or exit_blk.term.op != "return"
        or exit_blk.term.ret_reg != exit_blk.insts[0].dst
    ):
        return None

    # Validate body block: `x = elem; acc = acc + x; jump hdr`
    body = ir.blocks[body_bid]
    if body.term is None or body.term.op != "jump" or body.term.targets != (loop_bid,):
        return None
    if len(body.insts) != 5:
        return None
    st_x, ld_a, ld_x, add_op, st_a = body.insts
    expected_add = "i64_add" if is_i64 else "f64_add"
    if (
        st_x.op != "store_slot"
        or st_x.args[1] != seq_next.dst
        or ld_a.op != "load_slot"
        or ld_x.op != "load_slot"
        or add_op.op != expected_add
        or st_a.op != "store_slot"
        or st_a.args != (acc_slot, add_op.dst)
    ):
        return None
    x_slot = st_x.args[0]
    if x_slot == acc_slot:
        return None
    # For f64_add, order must be (acc, x) or (x, acc) — addition is commutative in IEEE-754!
    if {ld_a.args[0], ld_x.args[0]} != {acc_slot, x_slot} or set(add_op.args) != {ld_a.dst, ld_x.dst}:
        return None

    if is_i64:
        if acc_init == 0:
            cap = core.get_direct_kernel("sum_i64_seq_0")
            if cap is not None:
                return ("core.direct.sum_i64_seq_0", cap)
        return ("core.try_sum_i64_seq", functools.partial(core.try_sum_i64_seq, init_v=acc_init) if False else (lambda seq, _iv=acc_init: core.try_sum_i64_seq(seq, _iv)))
    else:
        if acc_init == 0.0:
            # Distinguish +0.0 vs -0.0: math.copysign(1.0, acc_init) > 0
            import math
            if math.copysign(1.0, acc_init) > 0.0:
                cap = core.get_direct_kernel("sum_f64_loop_0")
                if cap is not None:
                    return ("core.direct.sum_f64_loop_0", cap)
        return ("core.try_sum_f64_loop", lambda seq, _iv=acc_init: core.try_sum_f64_loop(seq, _iv))


def _match_dot_zip_loop(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """`acc = init; for a, b in zip(xs, ys): acc += a * b; return acc`."""
    if len(ir.params) != 2 or len(reachable) != 4:
        return None
    p0, p1 = ir.params
    is_i64 = _is_seq_i64(p0.ty) and _is_seq_i64(p1.ty) and ir.return_type == TypeKind.I64
    is_f64 = _is_seq_f64(p0.ty) and _is_seq_f64(p1.ty) and ir.return_type == TypeKind.F64
    if not (is_i64 or is_f64):
        return None

    entry = ir.blocks[ir.entry_block]
    if entry.term is None or entry.term.op != "jump" or len(entry.term.targets) != 1:
        return None
    rmap = _reg_map(entry)
    seq0_reg = seq1_reg = len0_reg = len1_reg = min_len_reg = None
    len_slot = None
    init_slots: dict[int, tuple[str, Any]] = {}
    for ins in entry.insts:
        if ins.op in ("const_i64", "const_f64"):
            continue
        elif ins.op == "load_slot":
            if ins.args == (p0.slot_id,) and seq0_reg is None:
                seq0_reg = ins.dst
            elif ins.args == (p1.slot_id,) and seq1_reg is None:
                seq1_reg = ins.dst
            else:
                return None
        elif ins.op == "seq_len":
            if ins.args == (seq0_reg,) and len0_reg is None:
                len0_reg = ins.dst
            elif ins.args == (seq1_reg,) and len1_reg is None:
                len1_reg = ins.dst
            else:
                return None
        elif ins.op == "i64_min":
            if set(ins.args) == {len0_reg, len1_reg} and min_len_reg is None:
                min_len_reg = ins.dst
            else:
                return None
        elif ins.op == "store_slot":
            sid, vreg = ins.args
            if vreg == min_len_reg and len_slot is None:
                len_slot = sid
            else:
                ci = _const_i64(rmap, vreg)
                cf = _const_f64(rmap, vreg)
                if ci is not None:
                    init_slots[sid] = ("i64", ci)
                elif cf is not None:
                    init_slots[sid] = ("f64", cf)
                else:
                    return None
        else:
            return None

    if None in (seq0_reg, seq1_reg, min_len_reg, len_slot):
        return None
    loop_bid = entry.term.targets[0]
    hdr = ir.blocks.get(loop_bid)
    if hdr is None or hdr.term is None or hdr.term.op != "branch" or len(hdr.insts) != 3:
        return None
    has_next, z0, z1 = hdr.insts
    if has_next.op != "seq_has_next" or z0.op != "zip_next_0" or z1.op != "zip_next_1":
        return None
    idx_slot, h_len_slot = has_next.args
    if h_len_slot != len_slot or init_slots.get(idx_slot) != ("i64", 0):
        return None
    del init_slots[idx_slot]
    if len(init_slots) != 1:
        return None
    (acc_slot, (acc_kind, acc_init)), = init_slots.items()
    if is_i64 and acc_kind != "i64":
        return None
    if is_f64 and acc_kind != "f64":
        return None
    if z0.args != (idx_slot, seq0_reg) or z1.args != (idx_slot, seq1_reg) or hdr.term.cond_reg != has_next.dst:
        return None

    body_bid, exit_bid = hdr.term.targets
    if {ir.entry_block, loop_bid, body_bid, exit_bid} != reachable:
        return None
    exit_blk = ir.blocks[exit_bid]
    if (
        len(exit_blk.insts) != 1
        or exit_blk.insts[0].op != "load_slot"
        or exit_blk.insts[0].args != (acc_slot,)
        or exit_blk.term is None
        or exit_blk.term.op != "return"
        or exit_blk.term.ret_reg != exit_blk.insts[0].dst
    ):
        return None

    body = ir.blocks[body_bid]
    if body.term is None or body.term.op != "jump" or body.term.targets != (loop_bid,) or len(body.insts) != 8:
        return None
    s0, s1, l0, l1, l2, mul_op, add_op, s_acc = body.insts
    exp_mul = "i64_mul" if is_i64 else "f64_mul"
    exp_add = "i64_add" if is_i64 else "f64_add"
    if (
        s0.op != "store_slot"
        or s1.op != "store_slot"
        or s0.args[1] != z0.dst
        or s1.args[1] != z1.dst
        or l0.op != "load_slot"
        or l1.op != "load_slot"
        or l2.op != "load_slot"
        or mul_op.op != exp_mul
        or add_op.op != exp_add
        or s_acc.op != "store_slot"
        or s_acc.args != (acc_slot, add_op.dst)
    ):
        return None
    a_slot, b_slot = s0.args[0], s1.args[0]
    loads = {l0.dst: l0.args[0], l1.dst: l1.args[0], l2.dst: l2.args[0]}
    if {loads.get(mul_op.args[0]), loads.get(mul_op.args[1])} != {a_slot, b_slot}:
        return None
    add_other = add_op.args[1] if add_op.args[0] == mul_op.dst else (add_op.args[0] if add_op.args[1] == mul_op.dst else None)
    if add_other is None or loads.get(add_other) != acc_slot:
        return None

    if is_i64:
        if acc_init == 0:
            cap = core.get_direct_kernel("dot_i64_loop_0")
            if cap is not None:
                return ("core.direct.dot_i64_loop_0", cap)
        return ("core.try_dot_i64_loop", lambda xs, ys, _iv=acc_init: core.try_dot_i64_loop(xs, ys, _iv))
    else:
        if acc_init == 0.0:
            import math
            if math.copysign(1.0, acc_init) > 0.0:
                cap = core.get_direct_kernel("dot_f64_loop_0")
                if cap is not None:
                    return ("core.direct.dot_f64_loop_0", cap)
        return ("core.try_dot_f64_loop", lambda xs, ys, _iv=acc_init: core.try_dot_f64_loop(xs, ys, _iv))


def _parse_cmp_against_const(blk: IRBlock, elem_slot: int, elem_reg_src: int, prefix: str) -> tuple[int, Any, int, int] | None:
    """Match `store_slot(elem_slot, elem_reg_src); load_slot(elem_slot); const; <prefix>_<cmp>; branch`."""
    if blk.term is None or blk.term.op != "branch" or len(blk.insts) != 4:
        return None
    st_x, i1, i2, cmp_ins = blk.insts
    if st_x.op != "store_slot" or st_x.args != (elem_slot, elem_reg_src):
        return None
    if not cmp_ins.op.startswith(prefix + "_") or blk.term.cond_reg != cmp_ins.dst:
        return None
    sym = cmp_ins.op[len(prefix) + 1 :]
    if sym not in _CMP_OP_CODE:
        return None
    rmap = {i1.dst: i1, i2.dst: i2}
    lhs, rhs = cmp_ins.args
    const_fn = _const_i64 if prefix == "i64" else _const_f64
    if _loaded_slot(rmap, lhs) == elem_slot and const_fn(rmap, rhs) is not None:
        return _CMP_OP_CODE[sym], const_fn(rmap, rhs), blk.term.targets[0], blk.term.targets[1]
    if _loaded_slot(rmap, rhs) == elem_slot and const_fn(rmap, lhs) is not None:
        return _CMP_OP_CODE[_CMP_FLIP[sym]], const_fn(rmap, lhs), blk.term.targets[0], blk.term.targets[1]
    return None


def _is_loop_continue(ir: IRFunction, bid: int, loop_bid: int) -> bool:
    if bid == loop_bid:
        return True
    blk = ir.blocks.get(bid)
    return (
        blk is not None
        and not blk.insts
        and blk.term is not None
        and blk.term.op == "jump"
        and blk.term.targets == (loop_bid,)
    )


def _match_filtered_i64_loop(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """Match BOTH:
      1. `c = init; for x in xs: if x <cmp> k: c += step; return c` (predicate count, i64/f64)
      2. `sum([scale * x + bias for x in xs if x <cmp> k])` (filtered affine sum, i64)
    """
    if len(ir.params) != 1 or len(reachable) not in (5, 6) or ir.return_type != TypeKind.I64:
        return None
    param = ir.params[0]
    is_i64 = _is_seq_i64(param.ty)
    is_f64 = _is_seq_f64(param.ty)
    if not (is_i64 or is_f64):
        return None
    entry = ir.blocks[ir.entry_block]
    parsed = _parse_single_seq_entry(ir, entry, param.slot_id, param.ty)
    if parsed is None:
        return None
    loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot = parsed
    if enum_cnt_slot is not None or len(init_slots) != 1:
        return None
    (acc_slot, (acc_kind, acc_init)), = init_slots.items()
    if acc_kind != "i64":
        return None

    hdr = ir.blocks[loop_bid]
    if len(hdr.insts) != 2:
        return None
    has_next, seq_next = hdr.insts
    if has_next.op != "seq_has_next" or seq_next.op != "seq_next" or seq_next.args != (idx_slot, seq_reg):
        return None
    if hdr.term.cond_reg != has_next.dst:
        return None
    body_bid, exit_bid = hdr.term.targets
    exit_blk = ir.blocks.get(exit_bid)
    if (
        exit_blk is None
        or len(exit_blk.insts) != 1
        or exit_blk.insts[0].op != "load_slot"
        or exit_blk.insts[0].args != (acc_slot,)
        or exit_blk.term is None
        or exit_blk.term.op != "return"
        or exit_blk.term.ret_reg != exit_blk.insts[0].dst
    ):
        return None

    body = ir.blocks.get(body_bid)
    if body is None or not body.insts or body.insts[0].op != "store_slot":
        return None
    elem_slot = body.insts[0].args[0]
    if elem_slot == acc_slot:
        return None
    cmp_parsed = _parse_cmp_against_const(body, elem_slot, seq_next.dst, "i64" if is_i64 else "f64")
    if cmp_parsed is None:
        return None
    cmp_code, thresh, true_bid, false_bid = cmp_parsed
    if true_bid in (ir.entry_block, loop_bid, body_bid, exit_bid):
        return None
    if {ir.entry_block, loop_bid, body_bid, true_bid, false_bid, exit_bid} != reachable:
        return None

    if not _is_loop_continue(ir, false_bid, loop_bid):
        return None
    true_blk = ir.blocks[true_bid]
    if true_blk.term is None or true_blk.term.op != "jump" or not _is_loop_continue(ir, true_blk.term.targets[0], loop_bid):
        return None

    # Pattern A: Predicate count (`acc += const_step`)
    if len(true_blk.insts) == 4:
        ld_a, c_step, add_i, st_a = true_blk.insts
        if (
            ld_a.op == "load_slot"
            and ld_a.args == (acc_slot,)
            and c_step.op == "const_i64"
            and add_i.op == "i64_add"
            and set(add_i.args) == {ld_a.dst, c_step.dst}
            and st_a.op == "store_slot"
            and st_a.args == (acc_slot, add_i.dst)
        ):
            step = int(c_step.args[0])
            if is_i64:
                return (
                    "core.try_count_cmp_i64",
                    lambda seq, _c=cmp_code, _t=thresh, _i=acc_init, _s=step: core.try_count_cmp_i64(seq, _c, _t, _i, _s),
                )
            return (
                "core.try_count_cmp_f64",
                lambda seq, _c=cmp_code, _t=thresh, _i=acc_init, _s=step: core.try_count_cmp_f64(seq, _c, _t, _i, _s),
            )

    # Pattern B: Filtered affine sum `acc += scale * x + bias` (i64 only, acc_init == 0)
    if is_i64 and acc_init == 0:
        rmap = _reg_map(true_blk)
        if not true_blk.insts or true_blk.insts[-1].op != "store_slot" or true_blk.insts[-1].args[0] != acc_slot:
            return None
        add_ins = rmap.get(true_blk.insts[-1].args[1])
        if add_ins is None or add_ins.op != "i64_add":
            return None
        a0, a1 = add_ins.args
        if _loaded_slot(rmap, a0) == acc_slot:
            term_reg = a1
        elif _loaded_slot(rmap, a1) == acc_slot:
            term_reg = a0
        else:
            return None
        # Verify every instruction in true_blk is part of the pure affine expression
        affine = _parse_affine_i64(rmap, term_reg, elem_slot)
        if affine is not None:
            scale, bias, used_regs = affine
            # Verify no unmodeled instructions exist in true_blk
            allowed = used_regs | {add_ins.dst, a0, a1}
            for ins in true_blk.insts[:-1]:
                if ins.dst not in allowed:
                    return None
            return (
                "core.try_fused_filter_affine_sum_i64",
                lambda seq, _c=cmp_code, _t=thresh, _sc=scale, _bi=bias: core.try_fused_filter_affine_sum_i64(seq, _c, _t, _sc, _bi, 0),
            )
    return None


def _parse_affine_i64(rmap: dict[int, IRInst], reg: int, x_slot: int) -> tuple[int, int, set[int]] | None:
    """Parse exact `scale * x + bias` (no overflow-changing reassociation) returning `(scale, bias, used_regs)`."""
    ins = rmap.get(reg)
    if ins is None:
        return None
    if ins.op == "load_slot" and ins.args == (x_slot,):
        return 1, 0, {reg}
    if ins.op == "i64_mul":
        l, r = ins.args
        cl = _const_i64(rmap, l)
        cr = _const_i64(rmap, r)
        if cr is not None and _loaded_slot(rmap, l) == x_slot:
            return cr, 0, {reg, l, r}
        if cl is not None and _loaded_slot(rmap, r) == x_slot:
            return cl, 0, {reg, l, r}
        return None
    if ins.op in ("i64_add", "i64_sub"):
        l, r = ins.args
        cr = _const_i64(rmap, r)
        if cr is not None:
            sub = _parse_affine_i64(rmap, l, x_slot)
            if sub is not None:
                sc, bi, used = sub
                return sc, bi + (cr if ins.op == "i64_add" else -cr), used | {reg, r}
        if ins.op == "i64_add":
            cl = _const_i64(rmap, l)
            if cl is not None:
                sub = _parse_affine_i64(rmap, r, x_slot)
                if sub is not None:
                    sc, bi, used = sub
                    return sc, bi + cl, used | {reg, l}
    return None


def _match_early_exit_enumerate(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """`for i, x in enumerate(xs, start): if x <cmp> k: return i; return default`."""
    if len(ir.params) != 1 or len(reachable) not in (5, 6) or ir.return_type != TypeKind.I64:
        return None
    param = ir.params[0]
    if not _is_seq_i64(param.ty):
        return None
    entry = ir.blocks[ir.entry_block]
    parsed = _parse_single_seq_entry(ir, entry, param.slot_id, param.ty)
    if parsed is None:
        return None
    loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot = parsed
    if enum_cnt_slot is None or len(init_slots) != 1 or enum_cnt_slot not in init_slots:
        return None
    start_val = int(init_slots[enum_cnt_slot][1])

    hdr = ir.blocks[loop_bid]
    if len(hdr.insts) != 3:
        return None
    has_next, enum_cnt, seq_next = hdr.insts
    if (
        has_next.op != "seq_has_next"
        or enum_cnt.op != "enum_next_cnt"
        or enum_cnt.args != (enum_cnt_slot,)
        or seq_next.op != "seq_next"
        or seq_next.args != (idx_slot, seq_reg)
        or hdr.term.cond_reg != has_next.dst
    ):
        return None
    body_bid, exit_bid = hdr.term.targets

    # Exit block: `return const_default`
    exit_blk = ir.blocks.get(exit_bid)
    if (
        exit_blk is None
        or len(exit_blk.insts) != 1
        or exit_blk.insts[0].op != "const_i64"
        or exit_blk.term is None
        or exit_blk.term.op != "return"
        or exit_blk.term.ret_reg != exit_blk.insts[0].dst
    ):
        return None
    default_val = int(exit_blk.insts[0].args[0])

    # Body block: store i, store x, load x, const k, i64_<cmp>, branch
    body = ir.blocks.get(body_bid)
    if body is None or body.term is None or body.term.op != "branch" or len(body.insts) != 5:
        return None
    st_i, st_x, c1, c2, cmp_ins = body.insts
    if (
        st_i.op != "store_slot"
        or st_i.args[1] != enum_cnt.dst
        or st_x.op != "store_slot"
        or st_x.args[1] != seq_next.dst
        or not cmp_ins.op.startswith("i64_")
        or body.term.cond_reg != cmp_ins.dst
    ):
        return None
    i_slot, x_slot = st_i.args[0], st_x.args[0]
    sym = cmp_ins.op[4:]
    if sym not in _CMP_OP_CODE:
        return None
    rmap = {c1.dst: c1, c2.dst: c2}
    lhs, rhs = cmp_ins.args
    if _loaded_slot(rmap, lhs) == x_slot and _const_i64(rmap, rhs) is not None:
        cmp_code, thresh = _CMP_OP_CODE[sym], _const_i64(rmap, rhs)
    elif _loaded_slot(rmap, rhs) == x_slot and _const_i64(rmap, lhs) is not None:
        cmp_code, thresh = _CMP_OP_CODE[_CMP_FLIP[sym]], _const_i64(rmap, lhs)
    else:
        return None

    true_bid, false_bid = body.term.targets
    if true_bid in (ir.entry_block, loop_bid, body_bid, exit_bid):
        return None
    if {ir.entry_block, loop_bid, body_bid, true_bid, false_bid, exit_bid} != reachable:
        return None
    if not _is_loop_continue(ir, false_bid, loop_bid):
        return None
    true_blk = ir.blocks[true_bid]
    if (
        len(true_blk.insts) != 1
        or true_blk.insts[0].op != "load_slot"
        or true_blk.insts[0].args != (i_slot,)
        or true_blk.term is None
        or true_blk.term.op != "return"
        or true_blk.term.ret_reg != true_blk.insts[0].dst
    ):
        return None

    return (
        "core.try_first_index_cmp_i64",
        lambda seq, _c=cmp_code, _t=thresh, _s=start_val, _d=default_val: core.try_first_index_cmp_i64(seq, _c, _t, _s, _d),
    )


def _match_count_byte(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """`c = init; for b in data: if b == needle: c += 1; return c` over bytes/bytearray + i64."""
    if len(ir.params) != 2 or len(reachable) not in (5, 6) or ir.return_type != TypeKind.I64:
        return None
    p_data, p_needle = ir.params
    if p_data.ty not in (TypeKind.BYTES, TypeKind.BYTEARRAY) or p_needle.ty != TypeKind.I64:
        return None
    entry = ir.blocks[ir.entry_block]
    parsed = _parse_single_seq_entry(ir, entry, p_data.slot_id, p_data.ty)
    if parsed is None:
        return None
    loop_bid, idx_slot, len_slot, seq_reg, init_slots, enum_cnt_slot = parsed
    if enum_cnt_slot is not None or len(init_slots) != 1:
        return None
    (acc_slot, (acc_kind, acc_init)), = init_slots.items()
    if acc_kind != "i64":
        return None

    hdr = ir.blocks[loop_bid]
    if len(hdr.insts) != 2:
        return None
    has_next, seq_next = hdr.insts
    if has_next.op != "seq_has_next" or seq_next.op != "seq_next" or seq_next.args != (idx_slot, seq_reg):
        return None
    if hdr.term.cond_reg != has_next.dst:
        return None
    body_bid, exit_bid = hdr.term.targets

    exit_blk = ir.blocks.get(exit_bid)
    if (
        exit_blk is None
        or len(exit_blk.insts) != 1
        or exit_blk.insts[0].op != "load_slot"
        or exit_blk.insts[0].args != (acc_slot,)
        or exit_blk.term is None
        or exit_blk.term.op != "return"
        or exit_blk.term.ret_reg != exit_blk.insts[0].dst
    ):
        return None

    body = ir.blocks.get(body_bid)
    if body is None or body.term is None or body.term.op != "branch" or len(body.insts) != 4:
        return None
    st_b, l1, l2, eq_ins = body.insts
    if (
        st_b.op != "store_slot"
        or st_b.args[1] != seq_next.dst
        or l1.op != "load_slot"
        or l2.op != "load_slot"
        or eq_ins.op != "i64_eq"
        or body.term.cond_reg != eq_ins.dst
    ):
        return None
    b_slot = st_b.args[0]
    if {l1.args[0], l2.args[0]} != {b_slot, p_needle.slot_id} or set(eq_ins.args) != {l1.dst, l2.dst}:
        return None

    true_bid, false_bid = body.term.targets
    if true_bid in (ir.entry_block, loop_bid, body_bid, exit_bid):
        return None
    if {ir.entry_block, loop_bid, body_bid, true_bid, false_bid, exit_bid} != reachable:
        return None
    if not _is_loop_continue(ir, false_bid, loop_bid):
        return None
    true_blk = ir.blocks[true_bid]
    if (
        true_blk.term is None
        or true_blk.term.op != "jump"
        or not _is_loop_continue(ir, true_blk.term.targets[0], loop_bid)
        or len(true_blk.insts) != 4
    ):
        return None
    ld_a, c1, add_i, st_a = true_blk.insts
    if (
        ld_a.op != "load_slot"
        or ld_a.args != (acc_slot,)
        or c1.op != "const_i64"
        or c1.args != (1,)
        or add_i.op != "i64_add"
        or set(add_i.args) != {ld_a.dst, c1.dst}
        or st_a.op != "store_slot"
        or st_a.args != (acc_slot, add_i.dst)
    ):
        return None

    if acc_init == 0:
        cap = core.get_direct_kernel("count_byte_0")
        if cap is not None:
            return ("core.direct.count_byte_0", cap)
    return ("core.try_count_byte_exact", lambda data, needle, _iv=acc_init: core.try_count_byte_exact(data, needle, _iv))


def _poly_add_coeff(a: _Operand, b: _Operand) -> _Operand | None:
    if a == 0:
        return b
    if b == 0:
        return a
    if isinstance(a, int) and isinstance(b, int):
        v = a + b
        return v if -(1 << 62) <= v <= (1 << 62) else None
    return None


def _poly_neg_coeff(a: _Operand) -> _Operand | None:
    if a == 0:
        return 0
    if isinstance(a, int):
        return -a
    return None


def _poly_mul_coeff(a: _Operand, b: _Operand) -> _Operand | None:
    if a == 0 or b == 0:
        return 0
    if a == 1:
        return b
    if b == 1:
        return a
    if isinstance(a, int) and isinstance(b, int):
        v = a * b
        return v if -(1 << 62) <= v <= (1 << 62) else None
    return None


def _eval_poly_term(
    rmap: dict[int, IRInst],
    reg: int,
    index_slot: int,
    params: dict[int, int],
    used: set[int],
) -> tuple[_Operand, _Operand, _Operand, _Operand] | None:
    """Symbolically prove `reg` is c0 + c1*i + c2*i^2 + c3*i^3 with constant/param coeffs."""
    used.add(reg)
    if _loaded_slot(rmap, reg) == index_slot:
        return (0, 1, 0, 0)
    inv = _range_operand(rmap, reg, params)
    if inv is not None:
        return (inv, 0, 0, 0)
    inst = rmap.get(reg)
    if inst is None:
        return None
    op = inst.op
    if op == "i64_neg" and len(inst.args) == 1:
        p = _eval_poly_term(rmap, inst.args[0], index_slot, params, used)
        if p is None:
            return None
        res = tuple(_poly_neg_coeff(c) for c in p)
        return None if any(c is None for c in res) else res  # type: ignore[return-value]
    if op in ("i64_add", "i64_sub") and len(inst.args) == 2:
        p1 = _eval_poly_term(rmap, inst.args[0], index_slot, params, used)
        p2 = _eval_poly_term(rmap, inst.args[1], index_slot, params, used)
        if p1 is None or p2 is None:
            return None
        if op == "i64_sub":
            neg2 = tuple(_poly_neg_coeff(c) for c in p2)
            if any(c is None for c in neg2):
                return None
            p2 = neg2  # type: ignore[assignment]
        res = tuple(_poly_add_coeff(a, b) for a, b in zip(p1, p2))
        return None if any(c is None for c in res) else res  # type: ignore[return-value]
    if op == "i64_mul" and len(inst.args) == 2:
        p1 = _eval_poly_term(rmap, inst.args[0], index_slot, params, used)
        p2 = _eval_poly_term(rmap, inst.args[1], index_slot, params, used)
        if p1 is None or p2 is None:
            return None
        out: list[_Operand] = [0, 0, 0, 0]
        for i, a in enumerate(p1):
            if a == 0:
                continue
            for j, b in enumerate(p2):
                if b == 0:
                    continue
                if i + j > 3:
                    return None
                prod = _poly_mul_coeff(a, b)
                if prod is None:
                    return None
                acc = _poly_add_coeff(out[i + j], prod)
                if acc is None:
                    return None
                out[i + j] = acc
        return (out[0], out[1], out[2], out[3])
    if op == "i64_pow" and len(inst.args) == 2:
        exp_lit = _const_i64(rmap, inst.args[1])
        if exp_lit not in (2, 3):
            return None
        used.add(inst.args[1])
        base = _eval_poly_term(rmap, inst.args[0], index_slot, params, used)
        if base is None:
            return None
        # Multiply base * base (and * base if exp == 3)
        def _pmul(x: tuple[_Operand, ...], y: tuple[_Operand, ...]) -> tuple[_Operand, ...] | None:
            o: list[_Operand] = [0, 0, 0, 0]
            for ii, aa in enumerate(x):
                if aa == 0:
                    continue
                for jj, bb in enumerate(y):
                    if bb == 0:
                        continue
                    if ii + jj > 3:
                        return None
                    pr = _poly_mul_coeff(aa, bb)
                    if pr is None:
                        return None
                    sm = _poly_add_coeff(o[ii + jj], pr)
                    if sm is None:
                        return None
                    o[ii + jj] = sm
            return tuple(o)
        sq = _pmul(base, base)
        if sq is None:
            return None
        if exp_lit == 2:
            return sq  # type: ignore[return-value]
        cu = _pmul(sq, base)
        return cu  # type: ignore[return-value]
    return None


def _match_poly_range_sum(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """Recognize exact degree-2 or degree-3 polynomial range summations via Faulhaber formulas."""
    if (
        len(reachable) != 4
        or ir.return_type != TypeKind.I64
        or not ir.uses_builtins
        or "range" not in ir.watched_globals
        or ir.inlined_calls
        or any(param.ty != TypeKind.I64 for param in ir.params)
        or not hasattr(core, "make_poly_kernel")
    ):
        return None
    params = {param.slot_id: index for index, param in enumerate(ir.params)}
    entry = ir.blocks[ir.entry_block]
    if entry.term is None or entry.term.op != "jump" or len(entry.term.targets) != 1:
        return None
    head = ir.blocks[entry.term.targets[0]]
    if head.term is None or head.term.op != "branch" or len(head.term.targets) != 2 or len(head.insts) != 2:
        return None
    body, end = (ir.blocks[target] for target in head.term.targets)
    if {entry.id, head.id, body.id, end.id} != reachable:
        return None
    if (
        end.term is None or end.term.op != "return" or len(end.insts) != 1
        or end.insts[0].op != "load_slot" or end.term.ret_reg != end.insts[0].dst
        or end.term.ret_ty != TypeKind.I64
    ):
        return None
    acc_slot, = end.insts[0].args
    if not entry.insts or entry.insts[-1].op != "range_init":
        return None
    idx_slot, stop_slot, step_slot, start_reg, stop_reg, step_reg = entry.insts[-1].args
    has_next, next_value = head.insts
    if (
        has_next.op != "range_has_next" or has_next.args != (idx_slot, stop_slot, step_slot)
        or head.term.cond_reg != has_next.dst
        or next_value.op != "range_next" or next_value.args != (idx_slot, step_slot)
    ):
        return None
    setup = _reg_map(entry)
    initializers = [inst for inst in entry.insts[:-1] if inst.dst is None]
    if len(initializers) != 1 or initializers[0].op != "store_slot":
        return None
    seed_slot, seed_reg = initializers[0].args
    if seed_slot != acc_slot or set(setup) != {start_reg, stop_reg, step_reg, seed_reg}:
        return None
    start, stop, step, seed = (_range_operand(setup, reg, params) for reg in (start_reg, stop_reg, step_reg, seed_reg))
    if None in (start, stop, step, seed):
        return None

    if body.term is None or body.term.op != "jump" or body.term.targets != (head.id,):
        return None
    if not 4 <= len(body.insts) <= 28:
        return None
    store_index, *expr, store_acc = body.insts
    if store_index.op != "store_slot" or store_acc.op != "store_slot":
        return None
    index_slot, index_reg = store_index.args
    update_slot, update_reg = store_acc.args
    if (
        index_reg != next_value.dst or update_slot != acc_slot
        or index_slot == acc_slot or index_slot in params or acc_slot in params
        or any(inst.dst is None for inst in expr)
    ):
        return None
    rmap = _reg_map(body)
    update = rmap.get(update_reg)
    if update is None or update.op != "i64_add" or len(update.args) != 2:
        return None
    old_acc, term = update.args
    if _loaded_slot(rmap, old_acc) != acc_slot:
        old_acc, term = term, old_acc
    if _loaded_slot(rmap, old_acc) != acc_slot:
        return None
    used: set[int] = set()
    poly = _eval_poly_term(rmap, term, index_slot, params, used)
    if poly is None:
        return None
    c0, c1, c2, c3 = poly
    if c2 == 0 and c3 == 0:
        return None
    if set(rmap) != used | {old_acc, update_reg}:
        return None
    cap = core.make_poly_kernel((start, stop, step, seed, c3, c2, c1, c0))
    if cap is None:
        return None
    return "core.direct.poly_range_sum", cap


def _eval_lin2_term(
    rmap: dict[int, IRInst],
    reg: int,
    slot_a: int,
    slot_b: int,
    params: dict[int, int],
    used: set[int],
) -> tuple[_Operand, _Operand] | None:
    """Symbolically prove `reg` is p * slot_a + q * slot_b (no constant bias)."""
    used.add(reg)
    ls = _loaded_slot(rmap, reg)
    if ls == slot_a:
        return (1, 0)
    if ls == slot_b:
        return (0, 1)
    inst = rmap.get(reg)
    if inst is None:
        return None
    op = inst.op
    if op == "i64_neg" and len(inst.args) == 1:
        sub = _eval_lin2_term(rmap, inst.args[0], slot_a, slot_b, params, used)
        if sub is None:
            return None
        p, q = _poly_neg_coeff(sub[0]), _poly_neg_coeff(sub[1])
        return None if p is None or q is None else (p, q)
    if op in ("i64_add", "i64_sub") and len(inst.args) == 2:
        l1 = _eval_lin2_term(rmap, inst.args[0], slot_a, slot_b, params, used)
        l2 = _eval_lin2_term(rmap, inst.args[1], slot_a, slot_b, params, used)
        if l1 is None or l2 is None:
            return None
        if op == "i64_sub":
            np, nq = _poly_neg_coeff(l2[0]), _poly_neg_coeff(l2[1])
            if np is None or nq is None:
                return None
            l2 = (np, nq)
        p = _poly_add_coeff(l1[0], l2[0])
        q = _poly_add_coeff(l1[1], l2[1])
        return None if p is None or q is None else (p, q)
    if op == "i64_mul" and len(inst.args) == 2:
        for c_reg, v_reg in ((inst.args[0], inst.args[1]), (inst.args[1], inst.args[0])):
            sc = _range_operand(rmap, c_reg, params)
            if sc is not None:
                used.add(c_reg)
                sub = _eval_lin2_term(rmap, v_reg, slot_a, slot_b, params, used)
                if sub is None:
                    return None
                p = _poly_mul_coeff(sc, sub[0])
                q = _poly_mul_coeff(sc, sub[1])
                return None if p is None or q is None else (p, q)
    return None


def _match_linear_recurrence2(ir: IRFunction, reachable: set[int]) -> tuple[str, Any] | None:
    """Recognize 2-state linear recurrence loops: a, b = b, (p*a + q*b) [% m] over range(...)."""
    if (
        len(reachable) != 4
        or ir.return_type != TypeKind.I64
        or not ir.uses_builtins
        or "range" not in ir.watched_globals
        or ir.inlined_calls
        or any(param.ty != TypeKind.I64 for param in ir.params)
        or not hasattr(core, "make_recurrence_kernel")
    ):
        return None
    params = {param.slot_id: index for index, param in enumerate(ir.params)}
    entry = ir.blocks[ir.entry_block]
    if entry.term is None or entry.term.op != "jump" or len(entry.term.targets) != 1:
        return None
    head = ir.blocks[entry.term.targets[0]]
    if head.term is None or head.term.op != "branch" or len(head.term.targets) != 2 or len(head.insts) != 2:
        return None
    body, end = (ir.blocks[target] for target in head.term.targets)
    if {entry.id, head.id, body.id, end.id} != reachable:
        return None
    if (
        end.term is None or end.term.op != "return" or len(end.insts) != 1
        or end.insts[0].op != "load_slot" or end.term.ret_reg != end.insts[0].dst
        or end.term.ret_ty != TypeKind.I64
    ):
        return None
    ret_slot, = end.insts[0].args
    if not entry.insts or entry.insts[-1].op != "range_init":
        return None
    idx_slot, stop_slot, step_slot, start_reg, stop_reg, step_reg = entry.insts[-1].args
    has_next, next_value = head.insts
    if (
        has_next.op != "range_has_next" or has_next.args != (idx_slot, stop_slot, step_slot)
        or head.term.cond_reg != has_next.dst
        or next_value.op != "range_next" or next_value.args != (idx_slot, step_slot)
    ):
        return None

    setup = _reg_map(entry)
    initializers = [inst for inst in entry.insts[:-1] if inst.dst is None]
    if len(initializers) != 2 or any(i.op != "store_slot" for i in initializers):
        return None
    s0, r0 = initializers[0].args
    s1, r1 = initializers[1].args
    if s0 == s1 or ret_slot not in (s0, s1):
        return None
    if set(setup) != {start_reg, stop_reg, step_reg, r0, r1}:
        return None
    start, stop, step, v0, v1 = (_range_operand(setup, reg, params) for reg in (start_reg, stop_reg, step_reg, r0, r1))
    if None in (start, stop, step, v0, v1):
        return None

    if body.term is None or body.term.op != "jump" or body.term.targets != (head.id,):
        return None
    if not 5 <= len(body.insts) <= 20:
        return None
    if body.insts[0].op != "store_slot" or body.insts[0].args[1] != next_value.dst:
        return None
    index_slot = body.insts[0].args[0]
    if index_slot in (s0, s1) or index_slot in params:
        return None

    stores = [(idx, inst.args[0], inst.args[1]) for idx, inst in enumerate(body.insts[1:], start=1) if inst.op == "store_slot"]
    if len(stores) != 2:
        return None
    # Both s0 and s1 must be updated exactly once, and ALL loads of s0/s1 must precede both stores!
    st_slots = {st[1] for st in stores}
    if st_slots != {s0, s1}:
        return None
    first_store_idx = min(st[0] for st in stores)
    if any(inst.dst is None and inst.op != "store_slot" for inst in body.insts[1:]):
        return None
    for idx, inst in enumerate(body.insts[1:], start=1):
        if idx > first_store_idx and inst.op != "store_slot":
            return None
    rmap = _reg_map(body)
    store_map = {sl: rg for _, sl, rg in stores}

    # Determine which slot is `a` (assigned old `b`) and which is `b` (assigned p*a + q*b [% m])
    if _loaded_slot(rmap, store_map[s0]) == s1:
        slot_a, slot_b = s0, s1
        a0, b0 = v0, v1
    elif _loaded_slot(rmap, store_map[s1]) == s0:
        slot_a, slot_b = s1, s0
        a0, b0 = v1, v0
    else:
        return None

    reg_a_new = store_map[slot_a]
    reg_b_new = store_map[slot_b]
    used: set[int] = {reg_a_new}
    mod_op: _Operand | None = None
    b_expr_reg = reg_b_new
    b_inst = rmap.get(reg_b_new)
    if b_inst is not None and b_inst.op == "i64_mod" and len(b_inst.args) == 2:
        mod_op = _range_operand(rmap, b_inst.args[1], params)
        if mod_op is None:
            return None
        used.add(reg_b_new)
        used.add(b_inst.args[1])
        b_expr_reg = b_inst.args[0]

    lin = _eval_lin2_term(rmap, b_expr_reg, slot_a, slot_b, params, used)
    if lin is None:
        return None
    p, q = lin
    if set(rmap) != used:
        return None

    return_b = (ret_slot == slot_b)
    plan = (start, stop, step, a0, b0, p, q, mod_op) if mod_op is not None else (start, stop, step, a0, b0, p, q)
    cap = core.make_recurrence_kernel(plan, return_b)
    if cap is None:
        return None
    return "core.direct.linear_recurrence2", cap


def match_repeated_membership(ir: IRFunction, membership_blocks: set[int]) -> bool:
    """Identify membership probes on CFG cycles, including nested loops."""
    indexed = False
    for bid in membership_blocks:
        seen = set()
        pending = list(ir.blocks[bid].term.targets)
        while pending:
            target = pending.pop()
            if target == bid:
                for inst in ir.blocks[bid].insts:
                    if inst.op == "seq_contains_i64":
                        inst.attrs["index"] = True
                indexed = True
                break
            if target not in seen:
                seen.add(target)
                pending.extend(ir.blocks[target].term.targets)
    return indexed


def match_precompiled_kernel(ir: IRFunction) -> tuple[str, Any] | None:
    """Return `(kernel_name, capsule_or_callable)` if `ir` matches a verified complete kernel shape."""
    if not CORE_AVAILABLE or ir.dependencies:
        return None
    reachable = _collect_reachable(ir)
    for matcher in (
        _match_builtin_sum_i64,
        _match_sum_loop,
        _match_affine_range_sum,
        _match_poly_range_sum,
        _match_linear_recurrence2,
        _match_dot_zip_loop,
        _match_filtered_i64_loop,
        _match_early_exit_enumerate,
        _match_count_byte,
    ):
        res = matcher(ir, reachable)
        if res is not None:
            return res
    return None
