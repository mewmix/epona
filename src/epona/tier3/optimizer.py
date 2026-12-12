"""Optimization and operation fusion passes over Tier 3 Typed IR."""

from __future__ import annotations

from epona.tier3.ir import IRFunction, IRInst, IRSlot
from epona.tier3.types import TypeKind


def fuse_list_sum_comprehensions(ir: IRFunction) -> bool:
    """Eliminate intermediate list allocations in `sum([expr for ... if ...])` patterns.

    Rewrites:
      list_new(L) -> acc = 0
      list_append(L, v) -> acc = acc + v
      fresh_list_sum(L) -> load(acc)
    whenever L never escapes (never materialized, aliased, or measured via len()).
    """
    list_uses: dict[int, set[str]] = {}
    for blk in ir.blocks.values():
        for inst in blk.insts:
            if inst.op in ("list_new", "list_append", "fresh_list_sum_i64", "fresh_list_sum_f64",
                           "fresh_list_materialize", "fresh_list_len", "list_repeat",
                           "fresh_list_get_i64", "fresh_list_get_f64", "fresh_list_set", "fresh_list_next"):
                sid = int(inst.args[0]) if inst.op != "fresh_list_next" else int(inst.args[1])
                list_uses.setdefault(sid, set()).add(inst.op)
            elif inst.op == "alias_list":
                list_uses.setdefault(int(inst.args[0]), set()).add("escape")
                list_uses.setdefault(int(inst.args[1]), set()).add("escape")

    fused_any = False
    for sid, ops in list_uses.items():
        if ops & {"escape", "fresh_list_materialize", "fresh_list_len", "list_repeat",
                  "fresh_list_get_i64", "fresh_list_get_f64", "fresh_list_set", "fresh_list_next"}:
            continue
        is_i64 = "fresh_list_sum_i64" in ops and "fresh_list_sum_f64" not in ops
        is_f64 = "fresh_list_sum_f64" in ops and "fresh_list_sum_i64" not in ops
        if not (is_i64 or is_f64):
            continue

        acc_ty = TypeKind.I64 if is_i64 else TypeKind.F64
        # Convert the synthetic list slot into a scalar accumulator slot!
        ir.slots[sid] = IRSlot(slot_id=sid, name=f"_fused_acc_{sid}", ty=acc_ty, is_fresh_list=False)
        fused_any = True

        for blk in ir.blocks.values():
            new_insts: list[IRInst] = []
            for inst in blk.insts:
                if inst.op == "list_new" and int(inst.args[0]) == sid:
                    r0 = ir.new_reg(acc_ty)
                    if is_i64:
                        new_insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                    else:
                        new_insts.append(IRInst("const_f64", dst=r0, ty=TypeKind.F64, args=(0.0,)))
                    new_insts.append(IRInst("store_slot", args=(sid, r0)))
                elif inst.op == "list_append" and int(inst.args[0]) == sid:
                    val_r = int(inst.args[1])
                    rcur = ir.new_reg(acc_ty)
                    rnext = ir.new_reg(acc_ty)
                    new_insts.append(IRInst("load_slot", dst=rcur, ty=acc_ty, args=(sid,)))
                    add_op = "i64_add" if is_i64 else "f64_add"
                    new_insts.append(IRInst(add_op, dst=rnext, ty=acc_ty, args=(rcur, val_r)))
                    new_insts.append(IRInst("store_slot", args=(sid, rnext)))
                elif inst.op in ("fresh_list_sum_i64", "fresh_list_sum_f64") and int(inst.args[0]) == sid:
                    new_insts.append(IRInst("load_slot", dst=inst.dst, ty=acc_ty, args=(sid,)))
                else:
                    new_insts.append(inst)
            blk.insts = new_insts

    if fused_any:
        ir.optimizations_applied.append("fusion:elim_intermediate_list")
    return fused_any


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
        "bool_eq", "bool_ne", "seq_len", "load_slot", "record_field",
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
    if any(s.is_fresh_list for s in ir.slots.values()) or ir.return_type in boxed_sequences:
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


def replace_append_only_list(ir):
    """Replace one private append-only i64 buffer by its sum and length.

    The allocation and sole ownership transfer must be in the entry block.
    Leave unused None results for ordinary DCE. Keep possibly raising operations.
    """
    entry = ir.blocks[ir.entry_block]
    fresh = {sid for sid, slot in ir.slots.items() if slot.is_fresh_list}
    if len(fresh) != 2:
        return False
    moves = [i for i in entry.insts if i.op == "alias_list"]
    if len(moves) != 1 or set(moves[0].args) != fresh:
        return False
    dst, source = moves[0].args
    pos = entry.insts.index(moves[0])
    if (pos == 0 or entry.insts[pos - 1].op != "list_new" or entry.insts[pos - 1].args != (source,)
            or ir.slots[dst].ty != TypeKind.LIST_I64):
        return False
    reads = {"fresh_list_sum_i64": dst, "fresh_list_len": source}
    for block in ir.blocks.values():
        for i in block.insts:
            if i is moves[0] or i is entry.insts[pos - 1]:
                continue
            if i.op in reads or i.op == "list_append":
                if i.args[0] != dst or (i.op == "list_append" and ir.reg_types[i.args[1]] != TypeKind.I64):
                    return False
            elif "list" in i.op or (i.op in ("load_slot", "store_slot") and i.args[0] in fresh):
                return False
    init = entry.insts[pos - 1]
    for sid in fresh:
        ir.slots[sid] = IRSlot(sid, "_reduction", TypeKind.I64)
    zero, one = ir.new_reg(TypeKind.I64), ir.new_reg(TypeKind.I64)
    for block in ir.blocks.values():
        new = []
        for i in block.insts:
            if i is init:
                new.extend((IRInst("const_i64", zero, TypeKind.I64, (0,)),
                            IRInst("const_i64", one, TypeKind.I64, (1,)),
                            IRInst("store_slot", args=(dst, zero)), IRInst("store_slot", args=(source, zero))))
            elif i is moves[0]:
                continue
            elif i.op in reads:
                new.append(IRInst("load_slot", i.dst, TypeKind.I64, (reads[i.op],)))
            elif i.op == "list_append":
                for sid, increment in ((dst, i.args[1]), (source, one)):
                    cur, nxt = ir.new_reg(TypeKind.I64), ir.new_reg(TypeKind.I64)
                    new.extend((IRInst("load_slot", cur, TypeKind.I64, (sid,)),
                                IRInst("i64_add", nxt, TypeKind.I64, (cur, increment)),
                                IRInst("store_slot", args=(sid, nxt))))
            else:
                new.append(i)
        block.insts = new
    ir.virtual_objects.add("append_only")
    return True


def _drop_unused_fields(ir):
    """Skip decoding fields assigned only to unread loop targets.

    Record length is checked separately, so removing a field read cannot
    suppress a short-buffer exception. Other producers may still deopt.
    """
    reads = set()
    fields = set()
    for block in ir.blocks.values():
        for inst in block.insts:
            if inst.op == "load_slot":
                reads.add(inst.args[0])
            elif inst.op == "record_field":
                fields.add(inst.dst)
    for block in ir.blocks.values():
        block.insts = [i for i in block.insts if not (
            i.op == "store_slot" and i.args[1] in fields and i.args[0] not in reads
        )]


def optimize_ir(ir: IRFunction) -> IRFunction:
    """Canonicalize IR before complete-kernel recognition or backend lowering."""
    fuse_list_sum_comprehensions(ir)
    constant_fold(ir)
    if ir.record_layout or ir.record_keys:
        _drop_unused_fields(ir)
    dead_code_eliminate(ir)
    simplify_empty_jumps(ir)

    ir.stream_inputs = _stream_sequence_inputs(ir)
    if ir.stream_inputs:
        ir.optimizations_applied.append("stream:boxed_sequence")
    if ir.virtual_objects:
        ir.optimizations_applied.extend("virtual:" + kind for kind in sorted(ir.virtual_objects))
    if ir.inlined_calls:
        ir.optimizations_applied.append(f"inline:scalar_leaf:{ir.inlined_calls}")
    ir.can_release_gil = (ir.has_loop or ir.is_recursive) and not ir.dependencies and not ir.virtual_objects and not ir.stream_inputs and all(
        p.ty != TypeKind.BYTEARRAY for p in ir.params
    )
    if ir.can_release_gil:
        ir.optimizations_applied.append("gil_free_native_loop")
    ir.optimizations_applied.append("deferred_materialization")
    return ir
