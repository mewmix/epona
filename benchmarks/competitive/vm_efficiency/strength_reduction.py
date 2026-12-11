"""Research-only Newton differences for a triangular induction expression."""

from collections import Counter

from epona.tier3.ir import IRInst, IRSlot
from epona.tier3.types import TypeKind
from epona.tier3.vm_compiler import _inst_uses


def literal(definitions, reg, value):
    inst = definitions.get(reg)
    return inst is not None and inst.op == 'const_i64' and inst.args == (value,)


def find_triangular(body, index_slot):
    """Match (v + j) * (v + j + 1) // 2 in one typed basic block."""
    defs = {inst.dst: inst for inst in body.insts if inst.dst is not None}
    for inst in body.insts:
        if inst.op != 'i64_floordiv' or not literal(defs, inst.args[1], 2):
            continue
        product = defs.get(inst.args[0])
        if product is None or product.op != 'i64_mul':
            continue
        for base_reg, plus_reg in (product.args, product.args[::-1]):
            base, plus = defs.get(base_reg), defs.get(plus_reg)
            if base is None or plus is None or base.op != 'i64_add' or plus.op != 'i64_add':
                continue
            for sum_reg, one_reg in (plus.args, plus.args[::-1]):
                same_sum = defs.get(sum_reg)
                if (not literal(defs, one_reg, 1) or same_sum is None or same_sum.op != 'i64_add'
                        or sorted(same_sum.args) != sorted(base.args)):
                    continue
                operands = [defs.get(reg) for reg in base.args]
                if any(op is None or op.op != 'load_slot' or op.ty != TypeKind.I64 for op in operands):
                    continue
                slots = [op.args[0] for op in operands]
                if slots.count(index_slot) == 1:
                    invariant = next(slot for slot in slots if slot != index_slot)
                    chain = {product.dst, base_reg, plus_reg, sum_reg, one_reg, inst.args[1]}
                    chain.update(base.args)
                    return inst, invariant, chain
    return None


def emit_i64(ir, block, op, *args):
    reg = ir.new_reg(TypeKind.I64)
    block.insts.append(IRInst(op, reg, TypeKind.I64, args))
    return reg


def reduce_triangular(ir):
    """Replace a proven unit-stride triangular term by two checked additions."""
    if len(ir.blocks) != 4:
        return False
    entry = ir.blocks[ir.entry_block]
    if entry.term is None or entry.term.op != 'jump':
        return False
    header = ir.blocks[entry.term.targets[0]]
    if header.term is None or header.term.op != 'branch':
        return False
    body, exit_block = (ir.blocks[bid] for bid in header.term.targets)
    if (len({entry.id, header.id, body.id, exit_block.id}) != 4 or body.term is None
            or body.term.op != 'jump' or body.term.targets != (header.id,)
            or exit_block.term is None or exit_block.term.op != 'return'):
        return False
    # The only header paths are a successful iterator test followed by one
    # enum step, or immediate exit. No continuation skips the state update.
    if [inst.op for inst in header.insts] != ['seq_has_next', 'enum_next_cnt', 'seq_next']:
        return False
    test, step, elem = header.insts
    if test.dst != header.term.cond_reg or any(inst.attrs.get('cond_reg') != test.dst for inst in (step, elem)):
        return False
    counter = step.args[0]
    if counter in (*test.args, elem.args[0]):
        return False
    entry_defs = {inst.dst: inst for inst in entry.insts if inst.dst is not None}
    init = [inst.args[1] for inst in entry.insts if inst.op == 'store_slot' and inst.args[0] == counter]
    if len(init) != 1 or not literal(entry_defs, init[0], 0):
        return False
    indexes = [(pos, inst.args[0]) for pos, inst in enumerate(body.insts)
               if inst.op == 'store_slot' and inst.args[1] == step.dst]
    if len(indexes) != 1:
        return False
    index_write, index_slot = indexes[0]
    match = find_triangular(body, index_slot)
    if match is None:
        return False
    term, invariant_slot, chain = match
    tracked = {counter, index_slot, invariant_slot}
    if len(tracked) != 3:
        return False
    if any(inst.op in ('range_init', 'range_next', 'seq_next', 'zip_next_0', 'zip_next_1',
                       'enum_next_cnt', 'fresh_list_next', 'self_call')
           for block in (entry, body) for inst in block.insts):
        return False
    if any(inst.op == 'store_slot' and inst.args[0] in tracked and pos != index_write
           for pos, inst in enumerate(body.insts)):
        return False
    # The invariant must have been initialized before entering the loop, and
    # every matched index load must see the particular enumeration snapshot.
    if invariant_slot not in {p.slot_id for p in ir.params} and not any(
            inst.op == 'store_slot' and inst.args[0] == invariant_slot for inst in entry.insts):
        return False
    if any(inst.dst in chain and inst.op == 'load_slot' and inst.args[0] == index_slot and pos <= index_write
           for pos, inst in enumerate(body.insts)):
        return False

    value_slot = max(ir.slots, default=-1) + 1
    delta_slot = value_slot + 1
    ir.slots[value_slot] = IRSlot(value_slot, '$triangular_value', TypeKind.I64)
    ir.slots[delta_slot] = IRSlot(delta_slot, '$triangular_delta', TypeKind.I64)
    seed = emit_i64(ir, entry, 'load_slot', invariant_slot)
    one = emit_i64(ir, entry, 'const_i64', 1)
    two = emit_i64(ir, entry, 'const_i64', 2)
    delta = emit_i64(ir, entry, 'i64_add', seed, one)
    product = emit_i64(ir, entry, 'i64_mul', seed, delta)
    value = emit_i64(ir, entry, 'i64_floordiv', product, two)
    entry.insts.extend((IRInst('store_slot', args=(value_slot, value)),
                        IRInst('store_slot', args=(delta_slot, delta))))

    term.op = 'load_slot'
    term.args = (value_slot,)
    readers = Counter()
    for block in ir.blocks.values():
        for inst in block.insts:
            readers.update(_inst_uses(inst))
        if block.term:
            readers.update((block.term.cond_reg, block.term.ret_reg, *block.term.ret_regs))
    kept = []
    for inst in reversed(body.insts):
        if inst.dst in chain and not readers[inst.dst]:
            readers.subtract(_inst_uses(inst))
        else:
            kept.append(inst)
    body.insts = kept[::-1]

    delta = emit_i64(ir, body, 'load_slot', delta_slot)
    updated_value = emit_i64(ir, body, 'i64_add', term.dst, delta)
    updated_delta = emit_i64(ir, body, 'i64_add', delta, one)
    body.insts.extend((IRInst('store_slot', args=(value_slot, updated_value)),
                       IRInst('store_slot', args=(delta_slot, updated_delta))))
    ir.optimizations_applied.append('strength:triangular_forward_differences')
    return True
