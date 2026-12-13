"""Compiler-free lowering from Tier 3 Typed IR to `_epona_core` Zig VM bytecode.

Compiles any supported `IRFunction` into a direct C-ABI `"epona.ctx_native_fn"`
`PyCapsule` in <0.2 ms with zero external compiler, zero subprocess invocation,
and full Limited-API 3.11+ portability.
"""

from __future__ import annotations

import struct
from typing import Any

from epona.native_loader import CORE_AVAILABLE, core
from epona.tier3.ir import IRFunction, IRInst
from epona.tier3.types import TypeKind

# Type tags (must match native/ir_vm.zig)
TY_NONE = 0
TY_I64 = 1
TY_F64 = 2
TY_BOOL = 3
TY_BYTES = 4
TY_BYTEARRAY = 5
TY_STR = 6
TY_LIST_I64 = 7
TY_LIST_F64 = 8
TY_TUPLE_I64 = 9
TY_TUPLE_F64 = 10
TY_TUPLE_RET = 11
TY_TUPLE2_I64_LIST_F64 = 12
TY_TUPLE2_I64_LIST_I64 = 13
TY_TUPLE2_I64_TUPLE_F64 = 14

_TY_MAP = {
    TypeKind.NONE: TY_NONE,
    TypeKind.I64: TY_I64,
    TypeKind.F64: TY_F64,
    TypeKind.BOOL: TY_BOOL,
    TypeKind.BYTES: TY_BYTES,
    # Both enter the VM as an invocation-local projected buffer.
    TypeKind.LIST_RECORDS: TY_BYTES,
    TypeKind.TUPLE_RECORDS: TY_BYTES,
    TypeKind.BYTEARRAY: TY_BYTEARRAY,
    TypeKind.STR: TY_STR,
    TypeKind.LIST_I64: TY_LIST_I64,
    TypeKind.LIST_F64: TY_LIST_F64,
    TypeKind.TUPLE_I64: TY_TUPLE_I64,
    TypeKind.TUPLE_F64: TY_TUPLE_F64,
    TypeKind.TUPLE2_I64_LIST_F64: TY_TUPLE2_I64_LIST_F64,
    TypeKind.TUPLE2_I64_LIST_I64: TY_TUPLE2_I64_LIST_I64,
    TypeKind.TUPLE2_I64_TUPLE_F64: TY_TUPLE2_I64_TUPLE_F64,
}

# Opcodes (must match native/ir_vm.zig)
OP_CONST = 1
OP_LOAD_SLOT = 2
OP_STORE_SLOT = 3
OP_MOV = 4
OP_CAST_I64_F64 = 5
OP_CAST_F64_I64 = 6
OP_I64_TO_BOOL = 7
OP_F64_TO_BOOL = 8
OP_BOOL_NOT = 9

OP_I64_ADD = 10
OP_I64_SUB = 11
OP_I64_MUL = 12
OP_I64_FLOORDIV = 13
OP_I64_MOD = 14
OP_I64_POW = 15
OP_I64_AND = 16
OP_I64_OR = 17
OP_I64_XOR = 18
OP_I64_LSHIFT = 19
OP_I64_RSHIFT = 20
OP_I64_NEG = 21
OP_I64_INVERT = 22
OP_I64_ABS = 23
OP_I64_MIN = 24
OP_I64_MAX = 25

OP_F64_ADD = 30
OP_F64_SUB = 31
OP_F64_MUL = 32
OP_F64_DIV = 33
OP_F64_FLOORDIV = 34
OP_F64_MOD = 35
OP_F64_POW = 36
OP_F64_NEG = 37
OP_F64_ABS = 38
OP_F64_MIN = 39
OP_F64_MAX = 40

OP_I64_CMP = 45
OP_F64_CMP = 46
OP_BOOL_CMP = 47
OP_I64_F64_CMP = 48
OP_F64_I64_CMP = 49

OP_MATH_UNARY = 50
OP_MATH_BINARY = 51

OP_JMP = 55
OP_BR = 56
OP_DEOPT = 57
OP_RET = 58
OP_SET_RET_TUP = 59
OP_RET_TUP = 60

OP_RANGE_INIT = 65
OP_RANGE_HAS_NEXT = 66
OP_RANGE_NEXT = 67
OP_SEQ_HAS_NEXT = 68
OP_SEQ_LEN = 69
OP_SEQ_GET = 70
OP_SEQ_NEXT = 71
OP_SEQ_SUM_I64 = 72
OP_SEQ_SUM_F64 = 73
OP_ENUM_NEXT_CNT = 74
OP_RECORD_LENGTH = 75
OP_RECORD_FIELD = 76

OP_FLIST_NEW = 80
OP_FLIST_REPEAT = 81
OP_FLIST_APPEND = 82
OP_FLIST_ALIAS = 83
OP_FLIST_LEN = 84
OP_FLIST_GET = 85
OP_FLIST_SET = 86
OP_FLIST_NEXT = 87
OP_FLIST_MAT = 88
OP_FLIST_SUM_I64 = 89
OP_FLIST_SUM_F64 = 90
OP_FLIST_RANGE = 91
OP_FLIST_COPY = 92
OP_FLIST_REV_PREFIX = 93
OP_FLIST_POP = 94

OP_SET_CALL_ARG = 95
OP_SELF_CALL = 96
OP_FLIST_INSERT = 97
OP_UNPACK_TUP2 = 98

_BINOP_MAP = {
    "i64_add": OP_I64_ADD,
    "i64_sub": OP_I64_SUB,
    "i64_mul": OP_I64_MUL,
    "i64_floordiv": OP_I64_FLOORDIV,
    "i64_mod": OP_I64_MOD,
    "i64_pow": OP_I64_POW,
    "i64_bitand": OP_I64_AND,
    "i64_bitor": OP_I64_OR,
    "i64_bitxor": OP_I64_XOR,
    "i64_lshift": OP_I64_LSHIFT,
    "i64_rshift": OP_I64_RSHIFT,
    "i64_min": OP_I64_MIN,
    "i64_max": OP_I64_MAX,
    "f64_add": OP_F64_ADD,
    "f64_sub": OP_F64_SUB,
    "f64_mul": OP_F64_MUL,
    "f64_div": OP_F64_DIV,
    "f64_floordiv": OP_F64_FLOORDIV,
    "f64_mod": OP_F64_MOD,
    "f64_pow": OP_F64_POW,
    "f64_min": OP_F64_MIN,
    "f64_max": OP_F64_MAX,
}

_UNOP_MAP = {
    "cast_i64_to_f64": OP_CAST_I64_F64,
    "f64_to_i64_trunc": OP_CAST_F64_I64,
    "i64_to_bool": OP_I64_TO_BOOL,
    "f64_to_bool": OP_F64_TO_BOOL,
    "bool_not": OP_BOOL_NOT,
    "i64_neg": OP_I64_NEG,
    "i64_invert": OP_I64_INVERT,
    "i64_abs": OP_I64_ABS,
    "f64_neg": OP_F64_NEG,
    "f64_abs": OP_F64_ABS,
}

_CMP_ID = {"lt": 0, "le": 1, "eq": 2, "ne": 3, "gt": 4, "ge": 5}

_MATH_UNARY = {
    "math_sqrt": 0,
    "math_sin": 1,
    "math_cos": 2,
    "math_tan": 3,
    "math_asin": 4,
    "math_acos": 5,
    "math_atan": 6,
    "math_radians": 7,
    "math_degrees": 8,
    "math_exp": 9,
    "math_log": 10,
    "math_log2": 11,
    "math_log10": 12,
    "math_fabs": 13,
    "math_floor": 14,
    "math_ceil": 15,
}

_MATH_BINARY = {
    "math_atan2": 0,
    "math_hypot": 1,
}

_INST_FMT = struct.Struct("=BBBBi")
_U64_FMT = struct.Struct("=Q")
_I64_FMT = struct.Struct("=q")
_F64_FMT = struct.Struct("=d")


def _inst_uses(inst: IRInst) -> list[int]:
    op = inst.op
    a = inst.args
    if op in ("const_i64", "const_f64", "const_bool", "const_none", "load_slot",
              "range_has_next", "range_next", "seq_has_next", "list_new", "list_copy",
              "fresh_list_len", "fresh_list_materialize", "fresh_list_sum_i64",
              "fresh_list_sum_f64", "alias_list", "unpack_tup2"):
        return []
    if op == "store_slot":
        return [int(a[1])]
    if op == "range_init":
        return [int(a[3]), int(a[4]), int(a[5])]
    if op in ("seq_next", "zip_next_0", "zip_next_1"):
        return [int(a[1]), int(inst.attrs["cond_reg"])]
    if op in ("enum_next_cnt", "fresh_list_next"):
        return [int(inst.attrs["cond_reg"])]
    if op == "list_repeat":
        return [int(a[1]), int(a[2])]
    if op == "list_range":
        return [int(a[1]), int(a[2]), int(a[3])]
    if op == "list_rev_prefix":
        return [int(a[1]), int(a[2])]
    if op == "list_append":
        return [int(a[1])]
    if op in ("fresh_list_get_i64", "fresh_list_get_f64", "fresh_list_pop"):
        return [int(a[1])]
    if op in ("fresh_list_set", "fresh_list_insert"):
        return [int(a[1]), int(a[2])]
    return [int(x) for x in a if isinstance(x, int)]

def _allocate_regs(ir: IRFunction, block_order: list[int]) -> tuple[dict[int, int], int] | None:
    """Allocate SSA registers to dense [0..255] physical registers.

    Uses direct 1:1 mapping when <= 255 SSA regs, otherwise recycles
    block-local dead temporaries via last-use liveness.
    """
    all_regs = sorted(r for r, ty in ir.reg_types.items() if ty not in (TypeKind.UNKNOWN, TypeKind.NONE))
    if len(all_regs) <= 255:
        return {r: i for i, r in enumerate(all_regs)}, max(len(all_regs), 1)

    # Identify cross-block registers (defined in one block, used in another)
    def_block: dict[int, int] = {}
    cross_block: set[int] = set()

    for bid in block_order:
        blk = ir.blocks[bid]
        for inst in blk.insts:
            if inst.dst is not None:
                def_block[inst.dst] = bid
            if inst.op == "unpack_tup2":
                def_block[int(inst.attrs["r1"])] = bid

    for bid in block_order:
        blk = ir.blocks[bid]
        for inst in blk.insts:
            for r in _inst_uses(inst):
                if def_block.get(r, bid) != bid:
                    cross_block.add(r)
        if blk.term is not None:
            t = blk.term
            if t.cond_reg is not None and def_block.get(t.cond_reg, bid) != bid:
                cross_block.add(t.cond_reg)
            if t.ret_reg is not None and def_block.get(t.ret_reg, bid) != bid:
                cross_block.add(t.ret_reg)
            for rr in t.ret_regs:
                if def_block.get(rr, bid) != bid:
                    cross_block.add(rr)

    rmap: dict[int, int] = {}
    next_phys = 0
    for r in sorted(cross_block):
        if r in ir.reg_types and ir.reg_types[r] not in (TypeKind.UNKNOWN, TypeKind.NONE):
            rmap[r] = next_phys
            next_phys += 1
    if next_phys > 250:
        return None

    base_phys = next_phys
    max_phys = next_phys

    for bid in block_order:
        blk = ir.blocks[bid]
        last_use: dict[int, int] = {}
        for idx, inst in enumerate(blk.insts):
            for r in _inst_uses(inst):
                last_use[r] = idx
        t = blk.term
        if t is not None:
            term_idx = len(blk.insts)
            if t.cond_reg is not None:
                last_use[t.cond_reg] = term_idx
            if t.ret_reg is not None:
                last_use[t.ret_reg] = term_idx
            for rr in t.ret_regs:
                last_use[rr] = term_idx

        free_pool: list[int] = []
        cur_phys = base_phys

        def _free_dead(step_idx: int) -> None:
            # Release any local reg whose last use was strictly before step_idx
            pass

        live_local: list[int] = []
        for idx, inst in enumerate(blk.insts):
            # Reclaim regs whose last use was at idx - 1
            if live_local:
                still = []
                for lr in live_local:
                    if last_use.get(lr, -1) < idx:
                        free_pool.append(rmap[lr])
                    else:
                        still.append(lr)
                live_local = still
            if inst.dst is not None and inst.dst not in rmap:
                if ir.reg_types.get(inst.dst) in (TypeKind.UNKNOWN, TypeKind.NONE):
                    continue
                if free_pool:
                    p = free_pool.pop()
                else:
                    p = cur_phys
                    cur_phys += 1
                    if cur_phys > 255:
                        return None
                rmap[inst.dst] = p
                live_local.append(inst.dst)
                if cur_phys > max_phys:
                    max_phys = cur_phys

    return rmap, max(max_phys, 1)


_IMPLICIT_SLOT_WRITES = {
    "range_init": (0, 1, 2), "range_next": (0,),
    "seq_next": (0,), "zip_next_1": (0,),
    "enum_next_cnt": (0,), "fresh_list_next": (0,),
}

_IMPLICIT_SLOT_READS = {
    "range_has_next": (0, 1, 2), "range_next": (0, 1), "seq_has_next": (0, 1),
    "seq_next": (0,), "zip_next_0": (0,), "zip_next_1": (0,),
    "enum_next_cnt": (0,), "fresh_list_next": (0,),
}

_CONDITIONAL_RESULTS = {"record_field", "seq_next", "zip_next_0", "zip_next_1", "enum_next_cnt", "fresh_list_next"}

_FORWARDABLE_RESULTS = {
    *_UNOP_MAP, *_BINOP_MAP, *_MATH_UNARY, *_MATH_BINARY,
    "const_i64", "const_f64", "const_bool", "range_next",
    "seq_len", "seq_get_i64", "seq_get_f64", "bytes_get_u8",
    "fresh_list_len", "fresh_list_get_i64", "fresh_list_get_f64",
}


def _coalesce_registers(ir, block_order, smap, rmap):
    """Assign copy endpoints a common cell when their live ranges agree."""
    if len(set(rmap.values())) != len(rmap):
        return None  # The legacy overflow allocator may share local temporaries.
    uses = {}
    definitions = {}
    load_results = set()
    accesses = {}
    implicit_slots = set()
    ordinary_slots = set(smap)
    for bid in block_order:
        block = ir.blocks[bid]
        for pos, inst in enumerate(block.insts):
            if inst.dst in rmap and inst.op not in _CONDITIONAL_RESULTS:
                definitions[inst.dst] = bid, pos
            if inst.op == "unpack_tup2":
                definitions[inst.attrs["r1"]] = bid, pos
            if inst.op in ("load_slot", "store_slot"):
                accesses.setdefault(inst.args[0], []).append((bid, pos, inst))
                if inst.op == "load_slot":
                    load_results.add(inst.dst)
            for reg in _inst_uses(inst):
                uses.setdefault(reg, []).append((bid, pos))
            for idx in _IMPLICIT_SLOT_WRITES.get(inst.op, ()):
                ordinary_slots.discard(inst.args[idx])
            for idx in _IMPLICIT_SLOT_READS.get(inst.op, ()):
                implicit_slots.add(inst.args[idx])
        term = block.term
        if term:
            for reg in (term.cond_reg, term.ret_reg, *term.ret_regs):
                if reg is not None:
                    uses.setdefault(reg, []).append((bid, len(block.insts)))

    private_slots = ordinary_slots - implicit_slots - {p.slot_id for p in ir.params}
    copies, eliminated = _forward_local_copies(accesses, private_slots, rmap, load_results, uses)
    aliases = {}
    for bid in block_order:
        insts = ir.blocks[bid].insts
        forwarded = {}
        for pos in range(1, len(insts)):
            store, producer = insts[pos], insts[pos - 1]
            if (store.op != "store_slot" or (bid, pos) in eliminated
                    or producer.op not in _FORWARDABLE_RESULTS):
                continue
            slot, reg = store.args
            if (slot in ordinary_slots and producer.dst == reg and reg in rmap
                    and uses.get(reg) == [(bid, pos)] and producer.ty == ir.slots[slot].ty):
                # This producer reads its operands before writing its result.
                aliases[reg] = smap[slot]
                forwarded[pos - 1] = slot
                eliminated.add((bid, pos))

        next_write = {}
        for pos in reversed(range(len(insts))):
            inst = insts[pos]
            if pos in forwarded:
                next_write[forwarded[pos]] = pos
            if inst.op == "store_slot" and (bid, pos) not in eliminated:
                next_write[inst.args[0]] = pos
            if (inst.op != "load_slot" or (bid, pos) in eliminated
                    or inst.dst not in rmap or inst.args[0] not in ordinary_slots):
                continue
            slot = inst.args[0]
            end = next_write.get(slot, len(insts) + 1)
            if all(use_bid == bid and pos < use_pos <= end for use_bid, use_pos in uses.get(inst.dst, ())):
                aliases[inst.dst] = smap[slot]
                eliminated.add((bid, pos))

    if not eliminated:
        return None
    nslots = max(1, len(smap))
    nregs = _allocate_shared_temporaries(rmap, definitions, uses, aliases, nslots, copies)
    if nregs > 255 or (len(rmap) <= 32 < nregs and nslots <= 16):
        return None
    aliases.update({result: aliases[source] for result, source in copies.items()})
    return aliases, nregs, eliminated


def _forward_local_copies(accesses, private_slots, rmap, load_results, uses):
    """Propagate a stored snapshot through a slot confined to a single block."""
    copies = {}
    eliminated = set()
    for slot in private_slots:
        refs = accesses.get(slot, ())
        if len(refs) < 2:
            continue
        bid, write, store = refs[0]
        if store.op != "store_slot":
            continue
        source = store.args[1]
        if source not in rmap or source in load_results:
            continue
        reads = refs[1:]
        if any(read_bid != bid or pos <= write or load.op != "load_slot" or load.dst not in rmap
               or any(use_bid != bid or use_pos <= pos for use_bid, use_pos in uses.get(load.dst, ()))
               for read_bid, pos, load in reads):
            continue
        eliminated.add((bid, write))
        for _, pos, load in reads:
            copies[load.dst] = source
            uses[source].extend(uses.pop(load.dst, ()))
            eliminated.add((bid, pos))
    return copies, eliminated


def _allocate_shared_temporaries(rmap, definitions, uses, aliases, nslots, copies):
    """Color local live intervals by linear scan and reserve cells for CFG edges."""
    locals_by_block = {}
    first_local = nslots
    for reg in rmap:
        if reg in aliases or reg in copies:
            continue
        definition = definitions.get(reg)
        readers = uses.get(reg, ())
        if definition is not None:
            bid, start = definition
            if all(reader_bid == bid and start <= pos for reader_bid, pos in readers):
                end = max((pos for _, pos in readers), default=start)
                locals_by_block.setdefault(bid, []).append((start, end, reg))
                continue
        aliases[reg] = first_local
        first_local += 1

    high_water = first_local
    for intervals in locals_by_block.values():
        live = []
        free = []
        next_cell = first_local
        for start, end, reg in sorted(intervals):
            still_live = []
            for last, cell in live:
                if last < start:
                    free.append(cell)
                else:
                    still_live.append((last, cell))
            live = still_live
            if free:
                cell = free.pop()
            else:
                cell = next_cell
                next_cell += 1
            aliases[reg] = cell
            live.append((end, cell))
        high_water = max(high_water, next_cell)
    return high_water


def compile_ir_to_vm_capsule(ir: IRFunction, *, resume_byte: int = 0, coalesce: bool = True, inspection: dict | None = None) -> Any | None:
    """Lower a Tier 3 `IRFunction` into an `_epona_core` VM `PyCapsule`, or None if unsupported."""
    if not CORE_AVAILABLE or not hasattr(core, "make_vm_kernel"):
        return None
    if len(ir.params) > 8:
        return None

    # Validate & map parameter types
    param_kinds = bytearray()
    for p in ir.params:
        tk = _TY_MAP.get(p.ty)
        if tk is None:
            return None
        param_kinds.append(tk)

    # Validate return type
    ret_tuple_kinds = bytearray()
    if ir.return_tuple_types:
        if len(ir.return_tuple_types) > (16 if resume_byte else 8):
            return None
        ret_kind = TY_TUPLE_RET
        for tty in ir.return_tuple_types:
            tk = _TY_MAP.get(tty)
            if tk not in (TY_I64, TY_F64, TY_BOOL):
                return None
            ret_tuple_kinds.append(tk)
    else:
        ret_kind = _TY_MAP.get(ir.return_type)
        if ret_kind not in (TY_I64, TY_F64, TY_BOOL, TY_NONE, TY_LIST_I64, TY_LIST_F64):
            return None

    if ir.is_recursive and ret_kind not in (TY_I64, TY_F64, TY_BOOL):
        return None

    # Map scalar/seq slots and fresh list slots
    smap: dict[int, int] = {}
    fmap: dict[int, int] = {}
    fresh_kinds = bytearray()
    for sid, slot in sorted(ir.slots.items()):
        if slot.is_fresh_list:
            if len(fmap) >= 16:
                return None
            fmap[sid] = len(fmap)
            fresh_kinds.append(TY_I64 if slot.ty == TypeKind.LIST_I64 else TY_F64)
        elif slot.ty != TypeKind.NONE:
            if len(smap) >= 64:
                return None
            smap[sid] = len(smap)

    param_slots = bytearray()
    for p in ir.params:
        if p.ty == TypeKind.NONE:
            param_slots.append(0)
        else:
            if p.slot_id not in smap:
                return None
            param_slots.append(smap[p.slot_id])

    # Collect reachable blocks in deterministic order (entry first)
    seen: set[int] = set()
    block_order: list[int] = []
    stack = [ir.entry_block]
    while stack:
        bid = stack.pop()
        if bid in seen or bid not in ir.blocks:
            continue
        seen.add(bid)
        block_order.append(bid)
        t = ir.blocks[bid].term
        if t is not None:
            for tgt in reversed(t.targets):
                if tgt not in seen:
                    stack.append(tgt)

    reg_alloc = _allocate_regs(ir, block_order)
    if reg_alloc is None:
        return None
    rmap, nregs = reg_alloc
    shared_slots = False
    eliminated = set()
    if coalesce:
        # The overflow allocator has already recycled SSA ids on large blocks.
        # Color prefix intervals from the original unique ids before encoding.
        sources = {r: r for r in rmap} if resume_byte else rmap
        allocation = _coalesce_registers(ir, block_order, smap, sources)
        if allocation is not None:
            rmap, nregs, eliminated = allocation
            shared_slots = True

    consts: list[int] = []
    const_idx_map: dict[int, int] = {}

    def intern_const_u64(bits: int) -> int:
        idx = const_idx_map.get(bits)
        if idx is None:
            idx = len(consts)
            consts.append(bits)
            const_idx_map[bits] = idx
        return idx

    # Emitted instructions as [op, dst, a, b, imm]; jumps/branches patched in pass 2
    insts: list[list[int]] = []
    block_pc: dict[int, int] = {}
    patches: list[tuple[int, int]] = []  # (inst_index, target_block_id)

    def emit(op: int, dst: int = 0, a: int = 0, b: int = 0, imm: int = 0) -> int:
        idx = len(insts)
        insts.append([op, dst, a, b, imm])
        return idx

    for bi, bid in enumerate(block_order):
        blk = ir.blocks[bid]
        block_pc[bid] = len(insts)
        next_bid = block_order[bi + 1] if bi + 1 < len(block_order) else None

        for pos, inst in enumerate(blk.insts):
            if (bid, pos) in eliminated:
                continue
            op = inst.op
            d = rmap[inst.dst] if (inst.dst is not None and inst.dst in rmap) else 0
            a = inst.args

            if op == "const_i64":
                bits = _U64_FMT.unpack(_I64_FMT.pack(int(a[0])))[0]
                emit(OP_CONST, d, 0, 0, intern_const_u64(bits))
            elif op == "const_f64":
                bits = _U64_FMT.unpack(_F64_FMT.pack(float(a[0])))[0]
                emit(OP_CONST, d, 0, 0, intern_const_u64(bits))
            elif op == "const_bool":
                emit(OP_CONST, d, 0, 0, intern_const_u64(1 if a[0] else 0))
            elif op == "const_none":
                pass
            elif op == "load_slot":
                sid = int(a[0])
                if ir.slots[sid].ty != TypeKind.NONE:
                    emit(OP_LOAD_SLOT, d, smap[sid])
            elif op == "store_slot":
                sid = int(a[0])
                if ir.slots[sid].ty != TypeKind.NONE and (not shared_slots or smap[sid] != rmap[int(a[1])]):
                    emit(OP_STORE_SLOT, smap[sid], rmap[int(a[1])])
            elif op in _UNOP_MAP:
                emit(_UNOP_MAP[op], d, rmap[int(a[0])])
            elif op in _BINOP_MAP:
                emit(_BINOP_MAP[op], d, rmap[int(a[0])], rmap[int(a[1])])
            elif op.startswith(("i64_", "f64_", "bool_")) and op.rsplit("_", 1)[-1] in _CMP_ID:
                cmp_id = _CMP_ID[op.rsplit("_", 1)[-1]]
                if op.startswith("i64_f64_"):
                    emit(OP_I64_F64_CMP, d, rmap[int(a[0])], rmap[int(a[1])], cmp_id)
                elif op.startswith("f64_i64_"):
                    emit(OP_F64_I64_CMP, d, rmap[int(a[0])], rmap[int(a[1])], cmp_id)
                elif op.startswith("i64_"):
                    emit(OP_I64_CMP, d, rmap[int(a[0])], rmap[int(a[1])], cmp_id)
                elif op.startswith("f64_"):
                    emit(OP_F64_CMP, d, rmap[int(a[0])], rmap[int(a[1])], cmp_id)
                elif op.startswith("bool_"):
                    emit(OP_BOOL_CMP, d, rmap[int(a[0])], rmap[int(a[1])], cmp_id)
                else:
                    return None
            elif op in _MATH_UNARY:
                emit(OP_MATH_UNARY, d, rmap[int(a[0])], 0, _MATH_UNARY[op])
            elif op in _MATH_BINARY:
                emit(OP_MATH_BINARY, d, rmap[int(a[0])], rmap[int(a[1])], _MATH_BINARY[op])
            elif op == "self_call":
                if len(a) > 8:
                    return None
                for ci, ar in enumerate(a):
                    emit(OP_SET_CALL_ARG, ci, rmap[int(ar)])
                emit(OP_SELF_CALL, d, len(a))
            elif op == "seq_len":
                emit(OP_SEQ_LEN, d, rmap[int(a[0])])
            elif op == "fresh_list_len":
                emit(OP_FLIST_LEN, d, fmap[int(a[0])])
            elif op in ("seq_get_i64", "seq_get_f64", "bytes_get_u8"):
                emit(OP_SEQ_GET, d, rmap[int(a[0])], rmap[int(a[1])])
            elif op in ("fresh_list_get_i64", "fresh_list_get_f64"):
                emit(OP_FLIST_GET, d, fmap[int(a[0])], rmap[int(a[1])])
            elif op == "fresh_list_set":
                emit(OP_FLIST_SET, fmap[int(a[0])], rmap[int(a[1])], rmap[int(a[2])])
            elif op == "seq_sum_i64":
                emit(OP_SEQ_SUM_I64, d, rmap[int(a[0])])
            elif op == "seq_sum_f64":
                emit(OP_SEQ_SUM_F64, d, rmap[int(a[0])])
            elif op == "record_length":
                emit(OP_RECORD_LENGTH, d, rmap[a[0]], 0, inst.attrs["stride"])
            elif op == "record_field":
                attr = inst.attrs
                operand = rmap[a[2]] | (attr["offset"] << 8) | (ord(attr["format"]) << 16) | (attr["big"] << 24)
                emit(OP_RECORD_FIELD, d, rmap[a[0]], rmap[a[1]], operand)
            elif op == "range_init":
                idx_s, stop_s, step_s, st_r, sp_r, step_r = (int(x) for x in a)
                imm = smap[stop_s] | (smap[step_s] << 8) | (rmap[step_r] << 16)
                emit(OP_RANGE_INIT, smap[idx_s], rmap[st_r], rmap[sp_r], imm)
            elif op == "range_has_next":
                idx_s, stop_s, step_s = (int(x) for x in a)
                emit(OP_RANGE_HAS_NEXT, d, smap[idx_s], smap[stop_s], smap[step_s])
            elif op == "range_next":
                idx_s, step_s = (int(x) for x in a)
                emit(OP_RANGE_NEXT, d, smap[idx_s], smap[step_s])
            elif op == "seq_has_next":
                idx_s, stop_s = (int(x) for x in a)
                emit(OP_SEQ_HAS_NEXT, d, smap[idx_s], smap[stop_s])
            elif op in ("seq_next", "zip_next_0", "zip_next_1"):
                idx_s, src_r = int(a[0]), int(a[1])
                cond_r = rmap[int(inst.attrs["cond_reg"])]
                adv = 0 if op == "zip_next_0" else 1
                emit(OP_SEQ_NEXT, d, smap[idx_s], rmap[src_r], cond_r | (adv << 8))
            elif op == "enum_next_cnt":
                cnt_s = int(a[0])
                cond_r = rmap[int(inst.attrs["cond_reg"])]
                emit(OP_ENUM_NEXT_CNT, d, smap[cnt_s], cond_r)
            elif op == "fresh_list_next":
                idx_s, fl_sid = int(a[0]), int(a[1])
                cond_r = rmap[int(inst.attrs["cond_reg"])]
                emit(OP_FLIST_NEXT, d, smap[idx_s], fmap[fl_sid], cond_r)
            elif op == "list_new":
                emit(OP_FLIST_NEW, fmap[int(a[0])])
            elif op == "list_repeat":
                lsid, val_r, n_r = int(a[0]), int(a[1]), int(a[2])
                emit(OP_FLIST_REPEAT, fmap[lsid], rmap[val_r], rmap[n_r])
            elif op == "list_append":
                emit(OP_FLIST_APPEND, fmap[int(a[0])], rmap[int(a[1])])
            elif op == "alias_list":
                emit(OP_FLIST_ALIAS, fmap[int(a[0])], fmap[int(a[1])])
            elif op == "fresh_list_materialize":
                emit(OP_FLIST_MAT, d, fmap[int(a[0])])
            elif op == "fresh_list_sum_i64":
                emit(OP_FLIST_SUM_I64, d, fmap[int(a[0])])
            elif op == "fresh_list_sum_f64":
                emit(OP_FLIST_SUM_F64, d, fmap[int(a[0])])
            elif op == "list_range":
                emit(OP_FLIST_RANGE, fmap[int(a[0])], rmap[int(a[1])], rmap[int(a[2])], rmap[int(a[3])])
            elif op == "list_copy":
                emit(OP_FLIST_COPY, fmap[int(a[0])], fmap[int(a[1])])
            elif op == "list_rev_prefix":
                emit(OP_FLIST_REV_PREFIX, fmap[int(a[0])], rmap[int(a[1])], rmap[int(a[2])])
            elif op == "fresh_list_pop":
                emit(OP_FLIST_POP, d, fmap[int(a[0])], rmap[int(a[1])])
            elif op == "fresh_list_insert":
                emit(OP_FLIST_INSERT, fmap[int(a[0])], rmap[int(a[1])], rmap[int(a[2])])
            elif op == "unpack_tup2":
                r1 = rmap[int(inst.attrs["r1"])]
                emit(OP_UNPACK_TUP2, d, r1, int(a[0]))
            else:
                return None

        term = blk.term
        if term is None:
            emit(OP_DEOPT)
        elif term.op == "jump":
            tgt = term.targets[0]
            if tgt != next_bid:
                pidx = emit(OP_JMP, 0, 0, 0, 0)
                patches.append((pidx, tgt))
        elif term.op == "branch":
            t_true, t_false = term.targets
            pidx = emit(OP_BR, 0, rmap[int(term.cond_reg)], 0, 0)
            patches.append((pidx, t_true))
            if t_false != next_bid:
                pidx2 = emit(OP_JMP, 0, 0, 0, 0)
                patches.append((pidx2, t_false))
        elif term.op == "deopt":
            emit(OP_DEOPT)
        elif term.op == "return":
            if ir.return_tuple_types:
                for ti, rr in enumerate(term.ret_regs):
                    emit(OP_SET_RET_TUP, ti, rmap[int(rr)])
                emit(OP_RET_TUP)
            elif ir.return_type == TypeKind.NONE:
                emit(OP_RET, 0, 0)
            else:
                emit(OP_RET, 0, rmap[int(term.ret_reg)])
        else:
            return None

    for pidx, tgt_bid in patches:
        if tgt_bid not in block_pc:
            return None
        insts[pidx][4] = block_pc[tgt_bid]

    if not insts:
        return None
    emit(OP_DEOPT)

    code_blob = b"".join(_INST_FMT.pack(op, dst, a, b, imm) for op, dst, a, b, imm in insts)
    consts_blob = b"".join(_U64_FMT.pack(c) for c in consts)

    capsule = core.make_vm_kernel(
        code_blob,
        consts_blob,
        bytes(param_kinds),
        bytes(param_slots),
        bytes(fresh_kinds),
        bytes(ret_tuple_kinds),
        max(len(smap), 1),
        nregs,
        ret_kind,
        block_pc[ir.entry_block],
        bool(ir.stream_inputs),
        bool(ir.is_recursive),
        bool(ir.can_release_gil),
        shared_slots,
        *((resume_byte,) if resume_byte else ()),
    )
    if capsule is not None and inspection is not None:
        names = {value: name[3:] for name, value in globals().items() if name.startswith("OP_")}
        counts = {}
        for op, *_ in insts:
            name = names.get(op, str(op))
            counts[name] = counts.get(name, 0) + 1
        inspection.update(static_instructions=len(insts), static_opcodes=counts)
    return capsule
