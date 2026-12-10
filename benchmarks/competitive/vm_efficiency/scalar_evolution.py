"""Bounded scalar evolution over Epona's existing checked integer IR."""

from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import product
from math import comb, lcm, prod

from epona.tier3.ir import IRBlock, IRInst, IRSlot, IRTerminator
from epona.tier3.types import TypeKind
from epona.tier3.vm_compiler import _inst_uses

IV = -1
ZERO = ()


def normalize(terms):
    result = tuple(sorted((powers, value) for powers, value in terms.items() if value))
    if len(result) > 24 or any(len(powers) > 6 or powers.count(IV) > 3
                              or abs(c.numerator).bit_length() > 62 or c.denominator > 64
                              for powers, c in result):
        raise ValueError('polynomial exceeds research bounds')
    return result


def constant(value):
    return (((), Fraction(value)),) if value else ZERO


def variable(slot):
    return (((slot,), Fraction(1)),)


def add(a, b, scale=1):
    terms = dict(a)
    for powers, c in b:
        terms[powers] = terms.get(powers, 0) + c * scale
    return normalize(terms)


def multiply(a, b):
    terms = {}
    for p, c in a:
        for q, d in b:
            powers = tuple(sorted(p + q))
            terms[powers] = terms.get(powers, 0) + c * d
    return normalize(terms)


def scalar(poly):
    if not poly:
        return 0
    if len(poly) == 1 and not poly[0][0] and poly[0][1].denominator == 1:
        return int(poly[0][1])
    return None


def integer_floor(a, divisor):
    if divisor is None or not 1 <= divisor <= 16:
        return None
    poly = normalize({powers: c / divisor for powers, c in a})
    modulus = lcm(*(c.denominator for _, c in poly))
    if modulus == 1:
        return poly
    names = sorted({slot for powers, _ in poly for slot in powers})
    if modulus ** len(names) > 256:
        return None
    lookup = {name: pos for pos, name in enumerate(names)}
    for residue in product(range(modulus), repeat=len(names)):
        numerator = sum(int(c * modulus) * prod(residue[lookup[s]] for s in powers)
                        for powers, c in poly)
        if numerator % modulus:
            return None
    return poly


def difference(poly, stride):
    terms = {}
    for powers, c in poly:
        degree = powers.count(IV)
        others = tuple(s for s in powers if s != IV)
        for j in range(degree):
            key = (IV,) * j + others
            terms[key] = terms.get(key, 0) + c * comb(degree, j) * stride ** (degree - j)
    return normalize(terms)


def expression(inst, values, names):
    op = inst.op
    if inst.ty != TypeKind.I64:
        return None
    if op == 'const_i64':
        return constant(inst.args[0])
    if op == 'load_slot':
        return names.get(inst.args[0])
    if op == 'i64_neg':
        a = values.get(inst.args[0])
        return None if a is None else add(ZERO, a, -1)
    if op not in ('i64_add', 'i64_sub', 'i64_mul', 'i64_pow', 'i64_floordiv'):
        return None
    a, b = (values.get(r) for r in inst.args)
    if a is None or b is None:
        return None
    if op == 'i64_add':
        return add(a, b)
    if op == 'i64_sub':
        return add(a, b, -1)
    if op == 'i64_mul':
        return multiply(a, b)
    number = scalar(b)
    if op == 'i64_floordiv':
        return integer_floor(a, number)
    if number not in (0, 1, 2, 3):
        return None
    out = constant(1)
    for _ in range(number):
        out = multiply(out, a)
    return out


@dataclass
class Loop:
    entry: IRBlock
    head: IRBlock
    body: IRBlock
    exit: IRBlock
    test: IRInst
    next: IRInst
    seed: int | None
    stop: int | None
    stride: int
    iterator_slots: set


def loop_shape(ir):
    if ir.is_recursive or len(ir.blocks) != 4:
        return None
    entry = ir.blocks[ir.entry_block]
    if not entry.term or entry.term.op != 'jump':
        return None
    head = ir.blocks[entry.term.targets[0]]
    if not head.term or head.term.op != 'branch':
        return None
    body, end = (ir.blocks[bid] for bid in head.term.targets)
    if (len({entry.id, head.id, body.id, end.id}) != 4 or not end.term or end.term.op != 'return'
            or not body.term or body.term.op != 'jump' or body.term.targets != (head.id,)):
        return None
    ops = [inst.op for inst in head.insts]
    defs = {ins.dst: ins for ins in entry.insts if ins.dst is not None}
    if ops == ['range_has_next', 'range_next']:
        test, step = head.insts
        idx, stop_slot, stride_slot = test.args
        if step.args != (idx, stride_slot):
            return None
        init = [inst for inst in entry.insts if inst.op == 'range_init' and inst.args[:3] == test.args]
        if len(init) != 1:
            return None
        _, _, _, seed, stop, inc = init[0].args
        literal = defs.get(inc)
        if literal is None or literal.op != 'const_i64' or not literal.args[0]:
            return None
        stride = literal.args[0]
        slots = set(test.args)
    elif ops == ['seq_has_next', 'enum_next_cnt', 'seq_next']:
        test, step, elem = head.insts
        counter = step.args[0]
        if counter in test.args or elem.args[0] != test.args[0]:
            return None
        if any(ins.attrs.get('cond_reg') != test.dst for ins in (step, elem)):
            return None
        init = [ins.args[1] for ins in entry.insts if ins.op == 'store_slot' and ins.args[0] == counter]
        if len(init) != 1 or init[0] not in defs or defs[init[0]].op != 'const_i64' or defs[init[0]].args != (0,):
            return None
        seed = stop = None
        stride, slots = 1, {*test.args, counter}
    else:
        return None
    if test.dst != head.term.cond_reg:
        return None
    if any(ins.op.startswith(('range_', 'seq_next', 'zip_next', 'fresh_list_next', 'enum_next', 'self_call'))
           for ins in body.insts):
        return None
    # An empty-loop bypass can skip the original header only when the exit
    # cannot observe its transient index, element or synthetic iterator state.
    header_regs = {ins.dst for ins in head.insts}
    if header_regs.intersection((*end.term.ret_regs, end.term.ret_reg)):
        return None
    if any(header_regs.intersection(_inst_uses(ins)) or
           (ins.op in ('load_slot', 'store_slot') and ins.args[0] in slots) for ins in end.insts):
        return None
    return Loop(entry, head, body, end, test, step, seed, stop, stride, slots)


class Emit:
    def __init__(self, ir, block):
        self.ir, self.block = ir, block
        self.constants = {}

    def op(self, op, *args, ty=TypeKind.I64):
        reg = self.ir.new_reg(ty)
        self.block.insts.append(IRInst(op, reg, ty, args))
        return reg

    def literal(self, value):
        if value not in self.constants:
            self.constants[value] = self.op('const_i64', value)
        return self.constants[value]

    def store(self, slot, value):
        self.block.insts.append(IRInst('store_slot', args=(slot, value)))

    def slot(self, label):
        slot = max(self.ir.slots, default=-1) + 1
        self.ir.slots[slot] = IRSlot(slot, label, TypeKind.I64)
        return slot

    def polynomial(self, poly, variables):
        denominator = lcm(*(c.denominator for _, c in poly))
        total = None
        for powers, coefficient in poly:
            factor = int(coefficient * denominator)
            regs = [variables[s] for s in powers]
            if factor != 1 or not regs:
                regs.append(self.literal(factor))
            value = regs[0]
            for reg in regs[1:]:
                value = self.op('i64_mul', value, reg)
            total = value if total is None else self.op('i64_add', total, value)
        if total is None:
            return self.literal(0)
        return total if denominator == 1 else self.op('i64_floordiv', total, self.literal(denominator))


def start_guard(ir, loop):
    bid = max(ir.blocks) + 1
    init = IRBlock(bid, term=IRTerminator('jump', (loop.head.id,)))
    # Empty loops also preserve the identity of an untouched Python seed.
    empty = IRBlock(bid + 1, term=IRTerminator('deopt'))
    ir.blocks.update({init.id: init, empty.id: empty})
    cond = Emit(ir, loop.entry).op(loop.test.op, *loop.test.args, ty=TypeKind.BOOL)
    loop.entry.term = IRTerminator('branch', (init.id, empty.id), cond_reg=cond)
    return Emit(ir, init)


def reduce_newton(ir):
    loop = loop_shape(ir)
    if loop is None:
        return False
    written = {ins.args[0] for ins in loop.body.insts if ins.op == 'store_slot'}
    ready = {p.slot_id for p in ir.params}
    ready.update(ins.args[0] for ins in loop.entry.insts if ins.op == 'store_slot')
    invariants = ready - written - loop.iterator_slots
    names = {s: variable(s) for s in invariants if ir.slots[s].ty == TypeKind.I64}
    values = {loop.next.dst: variable(IV)}
    modeled = {}
    try:
        for ins in loop.body.insts:
            if ins.op == 'store_slot' and ins.args[0] in written:
                count = sum(op.op == 'store_slot' and op.args[0] == ins.args[0] for op in loop.body.insts)
                if count == 1 and ins.args[1] == loop.next.dst and ins.args[0] not in loop.iterator_slots:
                    names[ins.args[0]] = variable(IV)
            value = expression(ins, values, names)
            if value is not None:
                values[ins.dst] = value
                modeled[ins.dst] = ins
    except ValueError:
        return False
    # Traverse backwards to choose the maximal exposed expressions. Keep any
    # inner expression with an independent use, and share equivalent roots.
    readers = Counter()
    for block in ir.blocks.values():
        for ins in block.insts:
            readers.update(_inst_uses(ins))
        if block.term:
            readers.update((block.term.cond_reg, block.term.ret_reg, *block.term.ret_regs))
    roots, dead, chains = {}, set(), {}
    try:
        for ins in reversed(loop.body.insts):
            if ins.dst not in modeled or ins.op in ('load_slot', 'const_i64'):
                continue
            if not readers[ins.dst]:
                dead.add(ins.dst)
                readers.subtract(_inst_uses(ins))
                continue
            poly = values[ins.dst]
            degree = max((p.count(IV) for p, _ in poly), default=0)
            if degree == 1:
                continue
            if poly not in chains:
                chain = [poly]
                for _ in range(degree):
                    chain.append(difference(chain[-1], loop.stride))
                chains[poly] = chain
            roots[ins.dst] = poly
            readers.subtract(_inst_uses(ins))
    except ValueError:
        return False
    if not roots:
        return False
    evolving = {p: q for chain in chains.values() for p, q in zip(chain, chain[1:])}
    states = set(roots.values()) | set(evolving)
    if len(states) > 12 or len(ir.slots) + len(states) >= 64:
        return False
    init = start_guard(ir, loop)
    variables = {IV: loop.seed if loop.seed is not None else init.literal(0)}
    polys = sorted(states | set(evolving.values()))
    for slot in sorted({s for poly in polys for powers, _ in poly for s in powers if s != IV}):
        variables[slot] = init.op('load_slot', slot)
    locations = {poly: init.slot('$evolution') for poly in polys if poly in states}
    constants = {}
    for poly in polys:
        reg = init.polynomial(poly, variables)
        if poly in locations:
            init.store(locations[poly], reg)
        else:
            constants[poly] = reg
    loop.body.insts = [ins for ins in loop.body.insts if ins.dst not in dead]
    for destination, poly in roots.items():
        ins = modeled[destination]
        ins.op, ins.args = 'load_slot', (locations[poly],)
    latch = Emit(ir, loop.body)
    prior = {p: latch.op('load_slot', s) for p, s in locations.items() if p in evolving or p in evolving.values()}
    for poly, delta in evolving.items():
        value = latch.op('i64_add', prior[poly], prior.get(delta, constants.get(delta)))
        latch.store(locations[poly], value)
    ir.optimizations_applied.append('strength:newton')
    return True


def affine_shape(ir, loop):
    if loop.seed is None or abs(loop.stride) > 2**63 - 1:
        return None
    stores = [ins for ins in loop.body.insts if ins.op == 'store_slot']
    indexes = {ins.args[0] for ins in stores if ins.args[1] == loop.next.dst}
    updates = [ins for ins in stores if ins.args[0] not in indexes]
    ready = {p.slot_id for p in ir.params}
    ready.update(ins.args[0] for ins in loop.entry.insts if ins.op == 'store_slot')
    changed = {ins.args[0] for ins in updates}
    if (not 1 <= len(updates) == len(changed) <= 2 or not changed <= ready
            or (changed | indexes) & loop.iterator_slots):
        return None
    local_values = {ins.dst for ins in loop.body.insts if ins.dst is not None}
    if local_values.intersection((*loop.exit.term.ret_regs, loop.exit.term.ret_reg)):
        return None
    if any(local_values.intersection(_inst_uses(ins)) for ins in loop.exit.insts):
        return None
    if any(ins.op == 'load_slot' and ins.args[0] in indexes for ins in loop.exit.insts):
        return None
    names = {s: variable(s) for s in ready - loop.iterator_slots - indexes
             if ir.slots[s].ty == TypeKind.I64}
    values, output = {}, {}
    for ins in loop.body.insts:
        if ins.op == 'store_slot':
            slot, reg = ins.args
            if slot not in indexes:
                if reg not in values:
                    return None
                output[slot] = values[reg]
            names.pop(slot, None)
            continue
        value = expression(ins, values, names)
        if value is None:
            return None
        values[ins.dst] = value
    for state, poly in output.items():
        slope, bias = {}, {}
        for powers, coefficient in poly:
            here = changed.intersection(powers)
            if not here:
                bias[powers] = coefficient
            elif here == {state} and powers.count(state) == 1:
                slope[tuple(name for name in powers if name != state)] = coefficient
            else:
                break
        else:
            others = changed - {state}
            total = next(iter(others), None)
            if total is None or output[total] == add(variable(total), variable(state)):
                # A polynomial integer-valued in x has integral slope and
                # bias separately at integer invariants (evaluate at 0 and 1).
                return state, total, normalize(slope), normalize(bias)
    return None


def reduce_affine(ir):
    loop = loop_shape(ir)
    if loop is None:
        return False
    try:
        shape = affine_shape(ir, loop)
    except ValueError:
        return False
    if shape is None or len(ir.slots) >= 58:
        return False
    state, total, slope, bias = shape
    init = start_guard(ir, loop)

    one = init.literal(1)
    lo, hi = (loop.seed, loop.stop) if loop.stride > 0 else (loop.stop, loop.seed)
    distance = init.op('i64_sub', hi, lo)
    numerator = init.op('i64_sub', distance, one)
    quotient = init.op('i64_floordiv', numerator, init.literal(abs(loop.stride)))
    trip_count = init.slot('$trip_count')
    init.store(trip_count, init.op('i64_add', quotient, one))
    variables = {s: init.op('load_slot', s) for s in sorted({s for p, _ in (*slope, *bias) for s in p})}
    a, b = init.slot('$affine_scale'), init.slot('$affine_bias')
    init.store(a, init.polynomial(slope, variables))
    init.store(b, init.polynomial(bias, variables))
    c = d = None
    if total is not None:
        c, d = init.slot('$sum_scale'), init.slot('$sum_bias')
        init.store(c, one)
        init.store(d, init.literal(0))

    # Reuse the old loop blocks for bit-test and application. Squaring happens
    # only when there is a remaining bit, avoiding needless checked overflow.
    apply, test = loop.body, loop.head
    advance = IRBlock(max(ir.blocks) + 1)
    square = IRBlock(advance.id + 1, term=IRTerminator('jump', (test.id,)))
    ir.blocks.update({advance.id: advance, square.id: square})
    test.insts.clear()
    apply.insts.clear()
    e = Emit(ir, test)
    count = e.op('load_slot', trip_count)
    odd = e.op('i64_bitand', count, one)
    cond = e.op('i64_to_bool', odd, ty=TypeKind.BOOL)
    test.term = IRTerminator('branch', (apply.id, advance.id), cond_reg=cond)

    e = Emit(ir, apply)
    x = e.op('load_slot', state)
    if total is not None:
        increase = e.op('i64_add', e.op('i64_mul', e.op('load_slot', c), x), e.op('load_slot', d))
        e.store(total, e.op('i64_add', e.op('load_slot', total), increase))
    e.store(state, e.op('i64_add', e.op('i64_mul', e.op('load_slot', a), x), e.op('load_slot', b)))
    apply.term = IRTerminator('jump', (advance.id,))

    e = Emit(ir, advance)
    remaining = e.op('i64_rshift', count, one)
    e.store(trip_count, remaining)
    cond = e.op('i64_to_bool', remaining, ty=TypeKind.BOOL)
    advance.term = IRTerminator('branch', (square.id, loop.exit.id), cond_reg=cond)

    e = Emit(ir, square)
    scale, bias_reg = e.op('load_slot', a), e.op('load_slot', b)
    if total is not None:
        sum_scale, sum_bias = e.op('load_slot', c), e.op('load_slot', d)
        e.store(c, e.op('i64_add', e.op('i64_mul', sum_scale, scale), sum_scale))
        e.store(d, e.op('i64_add', e.op('i64_mul', sum_scale, bias_reg), e.op('i64_add', sum_bias, sum_bias)))
    e.store(a, e.op('i64_mul', scale, scale))
    e.store(b, e.op('i64_add', e.op('i64_mul', scale, bias_reg), bias_reg))
    ir.optimizations_applied.append('strength:affine_sum' if total is not None else 'strength:affine_power')
    return True


def reduce_evolution(ir):
    return reduce_affine(ir) or reduce_newton(ir)
