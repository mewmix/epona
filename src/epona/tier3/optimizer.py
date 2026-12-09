"""Optimization and operation fusion passes over Tier 3 Typed IR."""

from __future__ import annotations

from epona.tier3.ir import IRFunction, IRInst, IRSlot
from epona.tier3.types import TypeKind


_FOLD_CONSUMERS = {"fresh_list_sum_i64": "sum", "fresh_list_len": "count"}


def fuse_dataflow(ir: IRFunction) -> bool:
    """Scalar-replace an append-only producer whose only consumers are folds.

    Keep one accumulator per distinct fold, even when the list is read multiple
    times. Propagate folds through a proven ownership transfer by copying the
    accumulator at the original transfer point.
    """
    uses: dict[int, set[str]] = {}
    transfers: dict[int, list[int]] = {}
    moved_sources: dict[int, int] = {}
    for block in ir.blocks.values():
        for inst in block.insts:
            for sid in inst.fresh_list_slots():
                uses.setdefault(sid, set()).add(inst.op)
            if inst.op == "alias_list":
                dst, src = inst.args
                transfers.setdefault(dst, []).append(src)
                moved_sources[src] = moved_sources.get(src, 0) + 1

    folds: dict[int, dict[str, int]] = {}

    def replace_list(sid: int, sinks: list[str]) -> None:
        accumulators = {sinks[0]: sid}
        ir.slots[sid] = IRSlot(sid, ir.slots[sid].name, TypeKind.I64)
        for sink in sinks[1:]:
            acc = max(ir.slots) + 1
            ir.slots[acc] = IRSlot(acc, f"_{sink}_{sid}", TypeKind.I64)
            accumulators[sink] = acc
        folds[sid] = accumulators

    for sid, ops in uses.items():
        sinks = [name for op, name in _FOLD_CONSUMERS.items() if op in ops]
        if not sinks:
            continue
        if "list_new" in ops and ops <= {"list_new", "list_append", *_FOLD_CONSUMERS}:
            replace_list(sid, sinks)
        elif ops <= {"alias_list", "list_append", *_FOLD_CONSUMERS} and len(transfers.get(sid, ())) == 1:
            src = transfers[sid][0]
            if moved_sources[src] == 1 and uses[src] <= {"list_new", "list_append", "alias_list"} and "list_new" in uses[src]:
                replace_list(src, sinks)
                replace_list(sid, sinks)

    if not folds:
        return False

    for block in ir.blocks.values():
        rewritten = []
        for inst in block.insts:
            slot_ids = inst.fresh_list_slots()
            sid = slot_ids[0] if slot_ids else None
            accumulators = folds.get(sid)
            if accumulators is None:
                rewritten.append(inst)
                continue
            if inst.op == "list_new":
                zero = ir.new_reg(TypeKind.I64)
                rewritten.append(IRInst("const_i64", zero, TypeKind.I64, (0,)))
                for acc in accumulators.values():
                    rewritten.append(IRInst("store_slot", args=(acc, zero)))
            elif inst.op == "list_append":
                for sink, acc in accumulators.items():
                    value = inst.args[1]
                    if sink == "count":
                        value = ir.new_reg(TypeKind.I64)
                        rewritten.append(IRInst("const_i64", value, TypeKind.I64, (1,)))
                    previous = ir.new_reg(TypeKind.I64)
                    total = ir.new_reg(TypeKind.I64)
                    rewritten.append(IRInst("load_slot", previous, TypeKind.I64, (acc,)))
                    rewritten.append(IRInst("i64_add", total, TypeKind.I64, (previous, value)))
                    rewritten.append(IRInst("store_slot", args=(acc, total)))
            elif inst.op in _FOLD_CONSUMERS:
                acc = accumulators[_FOLD_CONSUMERS[inst.op]]
                rewritten.append(IRInst("load_slot", inst.dst, TypeKind.I64, (acc,)))
            elif inst.op == "alias_list":
                for sink, acc in accumulators.items():
                    value = ir.new_reg(TypeKind.I64)
                    rewritten.append(IRInst("load_slot", value, TypeKind.I64, (folds[inst.args[1]][sink],)))
                    rewritten.append(IRInst("store_slot", args=(acc, value)))
        block.insts = rewritten

    ir.optimizations_applied.append("fusion:elim_intermediate_list")
    return True


def constant_fold(ir: IRFunction) -> bool:
    """Fold constant scalar arithmetic within each basic block."""
    folded = False
    for blk in ir.blocks.values():
        consts: dict[int, int | float | bool] = {}
        new_insts: list[IRInst] = []
        for inst in blk.insts:
            if inst.op in ("const_i64", "const_f64", "const_bool") and inst.dst is not None:
                consts[inst.dst] = inst.args[0]
                new_insts.append(inst)
                continue
            if inst.op in ("i64_add", "i64_sub", "i64_mul") and len(inst.args) == 2:
                a, b = inst.args
                if a in consts and b in consts:
                    va, vb = int(consts[a]), int(consts[b])
                    res = va + vb if inst.op == "i64_add" else va - vb if inst.op == "i64_sub" else va * vb
                    if -(1 << 63) <= res <= (1 << 63) - 1 and inst.dst is not None:
                        consts[inst.dst] = res
                        new_insts.append(IRInst("const_i64", dst=inst.dst, ty=TypeKind.I64, args=(res,)))
                        folded = True
                        continue
            if inst.op in ("f64_add", "f64_sub", "f64_mul") and len(inst.args) == 2:
                a, b = inst.args
                if a in consts and b in consts:
                    va, vb = float(consts[a]), float(consts[b])
                    res = va + vb if inst.op == "f64_add" else va - vb if inst.op == "f64_sub" else va * vb
                    if inst.dst is not None:
                        consts[inst.dst] = res
                        new_insts.append(IRInst("const_f64", dst=inst.dst, ty=TypeKind.F64, args=(res,)))
                        folded = True
                        continue
            new_insts.append(inst)
        blk.insts = new_insts

    if folded:
        ir.optimizations_applied.append("const_fold")
    return folded


def dead_code_eliminate(ir: IRFunction) -> bool:
    """Remove pure instructions whose destination register is never read."""
    pure_ops = {
        "const_i64", "const_f64", "const_bool", "const_none",
        "cast_i64_to_f64", "i64_to_bool", "f64_to_bool", "bool_not",
        "f64_add", "f64_sub", "f64_mul", "f64_neg", "f64_abs",
        "i64_bitand", "i64_bitor", "i64_bitxor", "i64_invert",
        "i64_lt", "i64_le", "i64_eq", "i64_ne", "i64_gt", "i64_ge",
        "f64_lt", "f64_le", "f64_eq", "f64_ne", "f64_gt", "f64_ge",
        "i64_f64_lt", "i64_f64_le", "i64_f64_eq", "i64_f64_ne", "i64_f64_gt", "i64_f64_ge",
        "f64_i64_lt", "f64_i64_le", "f64_i64_eq", "f64_i64_ne", "f64_i64_gt", "f64_i64_ge",
        "bool_eq", "bool_ne", "seq_len", "load_slot",
    }
    used_regs: set[int] = set()
    for blk in ir.blocks.values():
        for inst in blk.insts:
            # Record register arguments (skip slot_id args for slot ops)
            if inst.op == "store_slot":
                used_regs.add(int(inst.args[1]))
            elif inst.op == "list_append":
                used_regs.add(int(inst.args[1]))
            elif inst.op == "list_repeat":
                used_regs.add(int(inst.args[1]))
                used_regs.add(int(inst.args[2]))
            elif inst.op in ("fresh_list_get_i64", "fresh_list_get_f64"):
                used_regs.add(int(inst.args[1]))
            elif inst.op == "fresh_list_set":
                used_regs.add(int(inst.args[1]))
                used_regs.add(int(inst.args[2]))
            elif inst.op == "fresh_list_next":
                if "cond_reg" in inst.attrs:
                    used_regs.add(int(inst.attrs["cond_reg"]))
            elif inst.op == "range_init":
                for r in inst.args[3:6]:
                    used_regs.add(int(r))
            elif inst.op in ("seq_next", "zip_next_0", "zip_next_1"):
                used_regs.add(int(inst.args[1]))
                if "cond_reg" in inst.attrs:
                    used_regs.add(int(inst.attrs["cond_reg"]))
            elif inst.op == "enum_next_cnt":
                if "cond_reg" in inst.attrs:
                    used_regs.add(int(inst.attrs["cond_reg"]))
            elif inst.op in ("load_slot", "list_new", "fresh_list_materialize",
                             "fresh_list_sum_i64", "fresh_list_sum_f64", "fresh_list_len",
                             "range_has_next", "range_next", "seq_has_next", "alias_list",
                             "const_i64", "const_f64", "const_bool", "const_none"):
                pass
            else:
                for a in inst.args:
                    if isinstance(a, int):
                        used_regs.add(a)
        if blk.term:
            if blk.term.cond_reg is not None:
                used_regs.add(blk.term.cond_reg)
            if blk.term.ret_reg is not None:
                used_regs.add(blk.term.ret_reg)
            for rr in blk.term.ret_regs:
                used_regs.add(rr)

    removed = False
    for blk in ir.blocks.values():
        new_insts = []
        for inst in blk.insts:
            if inst.dst is not None and inst.op in pure_ops and inst.dst not in used_regs:
                removed = True
                continue
            new_insts.append(inst)
        blk.insts = new_insts

    if removed:
        ir.optimizations_applied.append("dce")
    return removed


def _stream_sequence_inputs(ir):
    boxed_sequences = {TypeKind.LIST_I64, TypeKind.LIST_F64, TypeKind.TUPLE_I64, TypeKind.TUPLE_F64}
    if not any(p.ty in boxed_sequences for p in ir.params) or ir.is_recursive:
        return False
    if any(s.is_fresh_list for s in ir.slots.values()) or (ir.return_type in boxed_sequences and not ir.return_tuple_types):
        return False
    ops = [ins.op for block in ir.blocks.values() for ins in block.insts]
    # A single iterator region can consume each input element once under the GIL.
    # Indexed multi-pass kernels keep their dense native buffers.
    return (ops.count("seq_has_next") == 1 and len(ops) <= 64
            and not any(op.startswith(("seq_get_", "seq_sum_", "range_init")) for op in ops))


def simplify_empty_jumps(ir: IRFunction) -> bool:
    """Thread edges past empty jump-only trampoline blocks (common on CPython 3.11)."""
    trampoline: dict[int, int] = {}
    for bid, blk in ir.blocks.items():
        if (
            bid != ir.entry_block
            and not blk.insts
            and blk.term is not None
            and blk.term.op == "jump"
            and len(blk.term.targets) == 1
            and blk.term.targets[0] != bid
        ):
            trampoline[bid] = blk.term.targets[0]
    if not trampoline:
        return False

    def resolve(tgt: int) -> int:
        seen: set[int] = set()
        cur = tgt
        while cur in trampoline and cur not in seen:
            seen.add(cur)
            cur = trampoline[cur]
        return cur

    changed = False
    for blk in ir.blocks.values():
        if blk.term is not None and blk.term.targets:
            new_targets = tuple(resolve(t) for t in blk.term.targets)
            if new_targets != blk.term.targets:
                blk.term.targets = new_targets
                changed = True
    if changed:
        ir.optimizations_applied.append("cfg:simplify_jumps")
    return changed


def _verify_projection_lifetimes(ir: IRFunction) -> None:
    """Keep borrowed dictionary values in scalar operations and guarded folds."""
    borrowed = {inst.dst for block in ir.blocks.values() for inst in block.insts if inst.op == "dict_get_i64"}
    if not borrowed:
        return
    slots = set()
    changed = True
    while changed:
        previous = len(borrowed) + len(slots)
        for block in ir.blocks.values():
            for inst in block.insts:
                if inst.op == "store_slot" and inst.args[1] in borrowed:
                    slots.add(inst.args[0])
                elif inst.op == "load_slot" and inst.args[0] in slots:
                    borrowed.add(inst.dst)
                elif inst.op in ("i64_abs", "i64_min", "i64_max", "i64_mod") and borrowed.intersection(inst.args):
                    borrowed.add(inst.dst)
        changed = len(borrowed) + len(slots) != previous

    escape_ops = {"list_append": 1, "list_repeat": 1, "fresh_list_insert": 2, "fresh_list_set": 2}
    for block in ir.blocks.values():
        term = block.term
        escapes = term is not None and term.op == "return" and (
            term.ret_reg in borrowed or borrowed.intersection(term.ret_regs)
        )
        if escapes or any(inst.op in escape_ops and inst.args[escape_ops[inst.op]] in borrowed for inst in block.insts):
            from epona.tier3.lifter import LiftError

            raise LiftError("projected dictionary value may escape with observable object identity")


def optimize_ir(ir: IRFunction) -> IRFunction:
    """Run all Tier 3 IR optimization & fusion passes."""
    record_types = (TypeKind.DICT, TypeKind.LIST_DICT, TypeKind.TUPLE_DICT)
    has_records = any(p.ty in record_types for p in ir.params)
    fuse_dataflow(ir)
    if has_records:
        _verify_projection_lifetimes(ir)
    constant_fold(ir)
    dead_code_eliminate(ir)
    simplify_empty_jumps(ir)

    membership_blocks = {bid for bid, block in ir.blocks.items()
                         if any(inst.op == "seq_contains_i64" for inst in block.insts)}
    if membership_blocks:
        from epona.tier3.kernel_matcher import match_repeated_membership

        if match_repeated_membership(ir, membership_blocks):
            ir.optimizations_applied.append("fusion:membership_index")
    ir.requires_vm = bool(membership_blocks) or has_records
    ir.stream_inputs = ir.requires_vm or _stream_sequence_inputs(ir)
    if ir.stream_inputs:
        ir.optimizations_applied.append("stream:boxed_sequence")
    if ir.inlined_calls:
        ir.optimizations_applied.append(f"inline:scalar_leaf:{ir.inlined_calls}")
    ir.can_release_gil = (ir.has_loop or ir.is_recursive) and not ir.dependencies and not ir.stream_inputs and all(
        p.ty != TypeKind.BYTEARRAY for p in ir.params
    )
    if ir.can_release_gil:
        ir.optimizations_applied.append("gil_free_native_loop")
    ir.optimizations_applied.append("deferred_materialization")
    return ir
