"""Compiler-free CPython 3.12 bytecode -> Guarded Object-Method Register VM lowerer.

Lowers general object-oriented Python functions and methods (attribute loads/stores,
nested attribute chains, polymorphic method calls, loops, scalar arithmetic,
guarded globals/builtins, constructors, fused global-attr constants, and
speculatively inlined small methods with polymorphic guards) into verified 8-byte
ObjOp instructions executed by native/object_vm.h under the GIL with exact
in-place CPython fallback.
"""

from __future__ import annotations

import struct
import sys
import types

from epona.native_loader import hook
from epona.tier3.fast_dis import get_instructions as _get_instructions

# CPython co_flags bits (avoid importing `inspect` on the hot compile path)
_CO_VARARGS = 0x04
_CO_VARKEYWORDS = 0x08
_CO_GENERATOR = 0x20
_CO_COROUTINE = 0x80
_CO_ITERABLE_COROUTINE = 0x100
_CO_ASYNC_GENERATOR = 0x200
_BAD_FLAGS = (
    _CO_VARARGS | _CO_VARKEYWORDS | _CO_GENERATOR |
    _CO_COROUTINE | _CO_ITERABLE_COROUTINE | _CO_ASYNC_GENERATOR
)

# Opcodes matching native/object_vm.h
OVM_LOAD_CONST          = 1
OVM_LOAD_GLOBAL         = 2
OVM_MOV                 = 3
OVM_LOAD_ATTR           = 4
OVM_STORE_ATTR          = 5
OVM_SUBSCR_GET          = 6
OVM_SUBSCR_SET          = 7
OVM_BINOP               = 8
OVM_UNARY               = 9
OVM_CMP                 = 10
OVM_JMP                 = 11
OVM_JMP_FALSE           = 12
OVM_JMP_TRUE            = 13
OVM_JMP_NONE            = 14
OVM_JMP_NOT_NONE        = 15
OVM_CALL_METHOD         = 16
OVM_CALL_FUNC           = 17
OVM_FOR_INIT            = 18
OVM_FOR_NEXT            = 19
OVM_BUILD_LIST          = 20
OVM_BUILD_TUPLE         = 21
OVM_SLICE               = 22
OVM_RETURN              = 23
OVM_RAISE_ASSERT        = 24
OVM_RAISE               = 25
OVM_UNPACK              = 26
OVM_STORE_GLOBAL        = 27
OVM_BUILD_MAP           = 28
OVM_MAP_ADD             = 29
OVM_LIST_APPEND         = 30
OVM_BUILD_CONST_KEY_MAP = 31
OVM_LOAD_GLOBAL_ATTR    = 32
OVM_GUARD_METHOD        = 33
OVM_LOAD_DEREF          = 34

_BINOP_MAP = {
    "+": 0, "-": 1, "*": 2, "/": 3, "//": 4, "%": 5,
    "&": 6, "|": 7, "^": 8, "<<": 9, ">>": 10, "**": 11,
}

_CMP_MAP = {
    "<": 0, "<=": 1, "==": 2, "!=": 3, ">": 4, ">=": 5,
}

OVM_MAX_REGS          = 64
OVM_MAX_ITERS         = 4
OVM_MAX_OPS           = 512
OVM_MAX_CONSTS        = 96
OVM_MAX_NAMES         = 64
OVM_MAX_GLOBALS       = 32
OVM_MAX_ATTR_ICS      = 64
OVM_MAX_STORE_ICS     = 48
OVM_MAX_METHOD_ICS    = 48
OVM_MAX_CALL_ICS      = 32
OVM_MAX_INLINE_GUARDS = 24
OVM_MAX_INLINE_DEPTH  = 2

_SUPPORTED_OPS = frozenset((
    "RESUME", "NOP", "COPY_FREE_VARS", "POP_TOP", "COPY", "SWAP",
    "PUSH_NULL", "LOAD_CONST", "LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_DEREF",
    "STORE_FAST", "LOAD_GLOBAL", "STORE_GLOBAL",
    "LOAD_ATTR", "STORE_ATTR",
    "BINARY_OP", "UNARY_NOT", "UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT",
    "COMPARE_OP", "IS_OP", "CONTAINS_OP",
    "BINARY_SUBSCR", "STORE_SUBSCR", "BINARY_SLICE",
    "BUILD_LIST", "BUILD_TUPLE", "BUILD_MAP", "BUILD_CONST_KEY_MAP", "MAP_ADD", "LIST_APPEND",
    "UNPACK_SEQUENCE",
    "GET_ITER", "FOR_ITER", "END_FOR",
    "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT",
    "POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE",
    "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE",
    "CALL", "RETURN_VALUE", "RETURN_CONST",
    "LOAD_ASSERTION_ERROR", "RAISE_VARARGS",
))

_LOOP_OPS = frozenset(("FOR_ITER", "GET_ITER", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"))


class _Decline(Exception):
    pass


def _req(cond: bool) -> None:
    if not cond:
        raise _Decline


class _NullMark:
    __slots__ = ()


class _MethodMark:
    __slots__ = ("recv", "name_idx", "name_str")

    def __init__(self, recv: int, name_idx: int, name_str: str) -> None:
        self.recv = recv
        self.name_idx = name_idx
        self.name_str = name_str


class _IterMark:
    __slots__ = ("slot", "elem_sample")

    def __init__(self, slot: int, elem_sample=None) -> None:
        self.slot = slot
        self.elem_sample = elem_sample


class _AssertMark:
    __slots__ = ()


_NULL_MARK = _NullMark()
_ASSERT_MARK = _AssertMark()


def _static_mro_lookup(cls: type, name: str):
    """Pure MRO dict lookup (zero descriptor invocation)."""
    for base in cls.__mro__:
        d = base.__dict__
        if name in d:
            return d[name]
    return None


def _safe_sample_attr(obj, name: str):
    """Side-effect-free attribute peek on a sample object without materializing __dict__."""
    if obj is None:
        return None
    cls = type(obj)
    if cls is type or type(cls) is not type:
        return None
    if cls.__getattribute__ is not object.__getattribute__:
        return None
    descr = _static_mro_lookup(cls, name)
    if descr is not None and type(descr) is not types.MemberDescriptorType:
        return None
    try:
        return object.__getattribute__(obj, name)
    except Exception:
        return None


def _dominant_seq_sample(seq):
    """Pick the most frequent element type's sample from a list/tuple (pure type feedback)."""
    if (type(seq) is not list and type(seq) is not tuple) or not seq:
        return None
    n = min(len(seq), 16)
    counts: dict[type, int] = {}
    samples: dict[type, object] = {}
    for k in range(n):
        el = seq[k]
        t = type(el)
        if type(t) is not type:
            return None
        counts[t] = counts.get(t, 0) + 1
        if t not in samples:
            samples[t] = el
    best_t = max(counts, key=counts.__getitem__)
    return samples[best_t]


def _analyze_stack_depths(insns) -> tuple[dict[int, int], set[int]]:
    """Compute exact stack height at each instruction offset and collect all jump targets."""
    idx_by_off = {ins.offset: i for i, ins in enumerate(insns)}
    targets: set[int] = set()
    depths: dict[int, int] = {insns[0].offset: 0}
    work = [0]

    while work:
        i = work.pop()
        ins = insns[i]
        d = depths[ins.offset]
        op = ins.opname
        _req(op in _SUPPORTED_OPS)

        if op in ("RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS"):
            continue

        if op in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            tgt = ins.argval
            targets.add(tgt)
            if tgt in depths:
                _req(depths[tgt] == d)
            else:
                depths[tgt] = d
                work.append(idx_by_off[tgt])
            continue

        if op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE",
                  "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
            nd = d - 1
            _req(nd >= 0)
            for tgt in (ins.argval, insns[i + 1].offset):
                if tgt == ins.argval:
                    targets.add(tgt)
                if tgt in depths:
                    _req(depths[tgt] == nd)
                else:
                    depths[tgt] = nd
                    work.append(idx_by_off[tgt])
            continue

        if op == "FOR_ITER":
            tgt = ins.argval
            targets.add(tgt)
            nd_next = d + 1
            nd_end = d
            for off, nd in ((insns[i + 1].offset, nd_next), (tgt, nd_end)):
                if off in depths:
                    _req(depths[off] == nd)
                else:
                    depths[off] = nd
                    work.append(idx_by_off[off])
            continue

        if op in ("RESUME", "NOP", "COPY_FREE_VARS", "SWAP", "UNARY_NOT", "UNARY_NEGATIVE",
                  "UNARY_POSITIVE", "UNARY_INVERT", "GET_ITER"):
            delta = 0
        elif op in ("POP_TOP", "STORE_FAST", "STORE_GLOBAL", "END_FOR"):
            delta = -1
        elif op in ("COPY", "PUSH_NULL", "LOAD_CONST", "LOAD_FAST", "LOAD_FAST_CHECK",
                    "LOAD_DEREF", "LOAD_ASSERTION_ERROR"):
            delta = 1
        elif op == "LOAD_GLOBAL":
            delta = 2 if (ins.arg & 1) else 1
        elif op == "LOAD_ATTR":
            delta = 1 if (ins.arg & 1) else 0
        elif op == "STORE_ATTR":
            delta = -2
        elif op in ("BINARY_OP", "COMPARE_OP", "IS_OP", "CONTAINS_OP", "BINARY_SUBSCR"):
            delta = -1
        elif op == "STORE_SUBSCR":
            delta = -3
        elif op == "BINARY_SLICE":
            delta = -2
        elif op in ("BUILD_LIST", "BUILD_TUPLE"):
            delta = 1 - ins.arg
        elif op == "BUILD_MAP":
            _req(ins.arg == 0)
            delta = 1
        elif op == "BUILD_CONST_KEY_MAP":
            delta = -ins.arg
        elif op == "MAP_ADD":
            delta = -2
        elif op == "LIST_APPEND":
            delta = -1
        elif op == "UNPACK_SEQUENCE":
            delta = ins.arg - 1
        elif op == "CALL":
            delta = -(ins.arg + 1)
        else:
            raise _Decline

        nd = d + delta
        _req(nd >= 0 and nd <= 28)
        if i + 1 < len(insns):
            nxt_off = insns[i + 1].offset
            if nxt_off in depths:
                _req(depths[nxt_off] == nd)
            else:
                depths[nxt_off] = nd
                work.append(i + 1)

    return depths, targets


class _Builder:
    __slots__ = (
        "globals_dict", "builtins_dict",
        "ops", "consts", "const_idx_map", "names", "name_idx_map",
        "global_names", "global_idx_map", "inline_guards",
        "nattr_ics", "nstore_ics", "nmethod_ics", "ncall_ics",
        "max_iters", "next_reg",
    )

    def __init__(self, globals_dict: dict, builtins_dict: dict) -> None:
        self.globals_dict = globals_dict
        self.builtins_dict = builtins_dict
        self.ops: list[list[int]] = []
        self.consts: list = []
        self.const_idx_map: dict[tuple[type, object], int] = {}
        self.names: list[str] = []
        self.name_idx_map: dict[str, int] = {}
        self.global_names: list[str] = []
        self.global_idx_map: dict[str, int] = {}
        self.inline_guards: list[tuple[type, str, object]] = []
        self.nattr_ics = 0
        self.nstore_ics = 0
        self.nmethod_ics = 0
        self.ncall_ics = 0
        self.max_iters = 0
        self.next_reg = 0

    def snapshot(self):
        return (
            len(self.ops), len(self.inline_guards),
            self.nattr_ics, self.nstore_ics, self.nmethod_ics, self.ncall_ics,
            self.next_reg,
        )

    def rollback(self, snap) -> None:
        (n_ops, n_ig, na, ns, nm, nc, nr) = snap
        del self.ops[n_ops:]
        del self.inline_guards[n_ig:]
        self.nattr_ics = na
        self.nstore_ics = ns
        self.nmethod_ics = nm
        self.ncall_ics = nc
        self.next_reg = nr

    def emit(self, op: int, dst: int = 0, a: int = 0, b: int = 0, aux: int = 0, extra: int = 0) -> int:
        _req(len(self.ops) < OVM_MAX_OPS)
        pc = len(self.ops)
        self.ops.append([op, dst, a, b, aux, extra])
        return pc

    def intern_const(self, val) -> int:
        if type(val) is float:
            key = (float, struct.pack(">d", val))
        elif type(val) in (int, bool, str, bytes, type(None)):
            key = (type(val), val)
        else:
            key = (type(val), id(val))
        idx = self.const_idx_map.get(key)
        if idx is None:
            _req(len(self.consts) < OVM_MAX_CONSTS)
            idx = len(self.consts)
            self.consts.append(val)
            self.const_idx_map[key] = idx
        return idx

    def intern_name(self, s: str) -> int:
        _req(type(s) is str)
        idx = self.name_idx_map.get(s)
        if idx is None:
            _req(len(self.names) < OVM_MAX_NAMES)
            idx = len(self.names)
            self.names.append(s)
            self.name_idx_map[s] = idx
        return idx

    def intern_global(self, s: str) -> int:
        _req(type(s) is str)
        idx = self.global_idx_map.get(s)
        if idx is None:
            _req(len(self.global_names) < OVM_MAX_GLOBALS)
            idx = len(self.global_names)
            self.global_names.append(s)
            self.global_idx_map[s] = idx
        return idx


def _eligible_inline_fn(fn, argc: int, globals_dict: dict, active_codes: set) -> bool:
    if type(fn) is not types.FunctionType:
        return False
    if fn.__globals__ is not globals_dict:
        return False
    code = fn.__code__
    if code in active_codes:
        return False
    if (code.co_argcount != argc + 1 or code.co_kwonlyargcount != 0 or
            code.co_freevars or code.co_cellvars or code.co_exceptiontable or
            (code.co_flags & _BAD_FLAGS) or len(code.co_code) > 180 or
            code.co_nlocals > 12):
        return False
    return True


def _lower_code(
    b: _Builder,
    code,
    *,
    local_map: list[int],
    stack_base: int,
    allow_loops: bool,
    ret_dst: int | None,
    ret_jumps: list[int] | None,
    reg_samples: dict[int, object],
    inline_depth: int,
    active_codes: set,
) -> None:
    insns = _get_instructions(code)
    _req(len(insns) >= 2 and (
        insns[0].opname == "RESUME" or
        (insns[0].opname == "COPY_FREE_VARS" and insns[1].opname == "RESUME")
    ))
    if not allow_loops:
        for ins in insns:
            if ins.opname in _LOOP_OPS:
                raise _Decline

    depths, targets = _analyze_stack_depths(insns)
    max_depth = max(depths.values()) if depths else 0
    _req(stack_base + max_depth + 8 <= OVM_MAX_REGS)
    if stack_base + max_depth + 2 > b.next_reg:
        b.next_reg = stack_base + max_depth + 2

    idx_by_off = {ins.offset: i for i, ins in enumerate(insns)}
    iter_slot_at: dict[int, list[tuple[int, int]]] = {insns[0].offset: []}
    if allow_loops:
        dfs = [0]
        while dfs:
            i = dfs.pop()
            ins = insns[i]
            istack = iter_slot_at[ins.offset]
            op = ins.opname
            if op in ("RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS"):
                continue
            if op in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
                tgt = ins.argval
                if tgt in iter_slot_at:
                    _req(iter_slot_at[tgt] == istack)
                else:
                    iter_slot_at[tgt] = list(istack)
                    dfs.append(idx_by_off[tgt])
                continue
            if op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE",
                      "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                for nxt in (ins.argval, insns[i + 1].offset):
                    if nxt in iter_slot_at:
                        _req(iter_slot_at[nxt] == istack)
                    else:
                        iter_slot_at[nxt] = list(istack)
                        dfs.append(idx_by_off[nxt])
                continue
            if op == "GET_ITER":
                nxt_stack = list(istack)
                slot = len(nxt_stack)
                _req(slot < OVM_MAX_ITERS)
                nxt_stack.append((depths[ins.offset] - 1, slot))
                if slot + 1 > b.max_iters:
                    b.max_iters = slot + 1
                nxt = insns[i + 1].offset
                if nxt in iter_slot_at:
                    _req(iter_slot_at[nxt] == nxt_stack)
                else:
                    iter_slot_at[nxt] = nxt_stack
                    dfs.append(i + 1)
                continue
            if op == "FOR_ITER":
                _req(len(istack) >= 1)
                for nxt in (ins.argval, insns[i + 1].offset):
                    if nxt in iter_slot_at:
                        _req(iter_slot_at[nxt] == istack)
                    else:
                        iter_slot_at[nxt] = list(istack)
                        dfs.append(idx_by_off[nxt])
                continue
            if op == "END_FOR":
                _req(len(istack) >= 1)
                nxt_stack = istack[:-1]
                if i + 1 < len(insns):
                    nxt = insns[i + 1].offset
                    if nxt in iter_slot_at:
                        _req(iter_slot_at[nxt] == nxt_stack)
                    else:
                        iter_slot_at[nxt] = nxt_stack
                        dfs.append(i + 1)
                continue
            if i + 1 < len(insns):
                nxt = insns[i + 1].offset
                if nxt in iter_slot_at:
                    _req(iter_slot_at[nxt] == istack)
                else:
                    iter_slot_at[nxt] = list(istack)
                    dfs.append(i + 1)
    else:
        for ins in insns:
            if ins.offset in depths:
                iter_slot_at[ins.offset] = []

    off_to_pc: dict[int, int] = {}
    patches: list[tuple[int, int]] = []

    def sreg(d: int) -> int:
        r = stack_base + d
        _req(r < OVM_MAX_REGS)
        return r

    def lreg(idx: int) -> int:
        return local_map[idx]

    vstack: list = []
    join_nulls: dict[int, frozenset[int]] = {}

    def record_join_nulls(tgt_off: int):
        npos = frozenset(idx for idx, it in enumerate(vstack) if it is _NULL_MARK)
        prev = join_nulls.get(tgt_off)
        if prev is None:
            join_nulls[tgt_off] = npos
        else:
            _req(prev == npos)

    def canonicalize_stack(tgt_off: int | None = None):
        for idx, item in enumerate(vstack):
            if type(item) is int:
                sr = sreg(idx)
                if item != sr:
                    for later in range(idx + 1, len(vstack)):
                        if vstack[later] == sr:
                            tmp = sreg(max_depth + 4)
                            b.emit(OVM_MOV, tmp, sr)
                            vstack[later] = tmp
                    b.emit(OVM_MOV, sr, item)
                    vstack[idx] = sr
            elif isinstance(item, _IterMark) or item is _NULL_MARK:
                pass
            else:
                raise _Decline
        if tgt_off is not None:
            record_join_nulls(tgt_off)

    def protect_local(phys_reg: int):
        for idx, item in enumerate(vstack):
            if item == phys_reg:
                sr = sreg(idx)
                if sr != phys_reg:
                    b.emit(OVM_MOV, sr, phys_reg)
                    vstack[idx] = sr
            elif isinstance(item, _MethodMark) and item.recv == phys_reg:
                sr = sreg(idx)
                b.emit(OVM_MOV, sr, phys_reg)
                item.recv = sr

    def is_pure_val(item) -> bool:
        return type(item) is int

    def can_fuse_store_fast(next_i: int) -> int | None:
        if next_i < nins and insns[next_i].opname == "STORE_FAST" and insns[next_i].offset not in targets:
            return lreg(insns[next_i].arg)
        return None

    def try_inline_method(recv: int, name_str: str, arg_regs: list[int], dst_slot: int) -> bool:
        if inline_depth >= OVM_MAX_INLINE_DEPTH:
            return False
        if len(b.inline_guards) >= OVM_MAX_INLINE_GUARDS or len(b.ops) + 32 >= OVM_MAX_OPS:
            return False
        sample_recv = reg_samples.get(recv)
        if sample_recv is None:
            return False
        cls = type(sample_recv)
        if cls is type or type(cls) is not type or cls.__getattribute__ is not object.__getattribute__:
            return False
        fn = _static_mro_lookup(cls, name_str)
        if not _eligible_inline_fn(fn, len(arg_regs), b.globals_dict, active_codes):
            return False

        callee_code = fn.__code__
        # Determine which callee parameters are never stored to (can be aliased directly!)
        callee_insns = _get_instructions(callee_code)
        stored_locals = set()
        for ci in callee_insns:
            if ci.opname == "STORE_FAST":
                stored_locals.add(ci.arg)
            elif ci.opname in _LOOP_OPS:
                return False

        snap = b.snapshot()
        try:
            guard_idx = len(b.inline_guards)
            b.inline_guards.append((cls, name_str, fn))
            guard_pc = b.emit(OVM_GUARD_METHOD, recv, 0, 0, 0, guard_idx)

            # Allocate disjoint register base above everything live in caller
            callee_base = max(b.next_reg, sreg(len(vstack) + 2), recv + 1)
            if arg_regs:
                callee_base = max(callee_base, max(arg_regs) + 1)
            if dst_slot != 255:
                callee_base = max(callee_base, dst_slot + 1)

            callee_nlocals = callee_code.co_nlocals
            callee_local_map: list[int] = [0] * callee_nlocals
            cur_reg = callee_base
            param_regs = [recv] + list(arg_regs)
            callee_samples: dict[int, object] = {}

            for p_idx in range(callee_nlocals):
                if p_idx < len(param_regs) and p_idx not in stored_locals:
                    # Direct alias — ZERO OVM_MOV!
                    pr = param_regs[p_idx]
                    callee_local_map[p_idx] = pr
                    if pr in reg_samples:
                        callee_samples[pr] = reg_samples[pr]
                else:
                    _req(cur_reg < OVM_MAX_REGS)
                    callee_local_map[p_idx] = cur_reg
                    if p_idx < len(param_regs):
                        b.emit(OVM_MOV, cur_reg, param_regs[p_idx])
                        if param_regs[p_idx] in reg_samples:
                            callee_samples[cur_reg] = reg_samples[param_regs[p_idx]]
                    cur_reg += 1

            callee_ret_jumps: list[int] = []
            active_codes.add(callee_code)
            try:
                _lower_code(
                    b,
                    callee_code,
                    local_map=callee_local_map,
                    stack_base=cur_reg,
                    allow_loops=False,
                    ret_dst=dst_slot,
                    ret_jumps=callee_ret_jumps,
                    reg_samples=callee_samples,
                    inline_depth=inline_depth + 1,
                    active_codes=active_codes,
                )
            finally:
                active_codes.discard(callee_code)

            # Jump over fallback after inline path finishes
            end_jump = b.emit(OVM_JMP, 0, 0, 0, 0)
            callee_ret_jumps.append(end_jump)

            # Patch guard miss target to normal OVM_CALL_METHOD fallback
            miss_pc = len(b.ops)
            b.ops[guard_pc][4] = miss_pc
            argc = len(arg_regs)
            name_idx = b.intern_name(name_str)
            if argc == 0:
                arg_base = 0
            elif argc == 1 or all(arg_regs[k] == arg_regs[0] + k for k in range(argc)):
                arg_base = arg_regs[0]
            else:
                arg_base = max(sreg(len(vstack) + 1), recv + 1, max(arg_regs) + 1)
                _req(arg_base + argc <= OVM_MAX_REGS)
                for k, ar in enumerate(arg_regs):
                    b.emit(OVM_MOV, arg_base + k, ar)
            _req(b.nmethod_ics < OVM_MAX_METHOD_ICS)
            ic = b.nmethod_ics
            b.nmethod_ics += 1
            b.emit(OVM_CALL_METHOD, dst_slot, recv, arg_base,
                   (argc & 0xFF) | ((name_idx & 0xFF) << 8), ic)

            done_pc = len(b.ops)
            for jpc in callee_ret_jumps:
                b.ops[jpc][4] = done_pc
            return True
        except (_Decline, IndexError, KeyError, ValueError):
            b.rollback(snap)
            return False

    i = 0
    nins = len(insns)
    while i < nins:
        ins = insns[i]
        off = ins.offset
        if off not in depths:
            i += 1
            continue

        if off in targets:
            if i > 0 and insns[i - 1].opname not in (
                "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT",
                "RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS",
            ):
                canonicalize_stack(off)
            d = depths[off]
            istack = iter_slot_at[off]
            old_iters = {it.slot: it.elem_sample for it in vstack if isinstance(it, _IterMark)}
            vstack = [sreg(k) for k in range(d)]
            for id_depth, islot in istack:
                _req(0 <= id_depth < d)
                vstack[id_depth] = _IterMark(islot, old_iters.get(islot))
            for nidx in join_nulls.get(off, ()):
                _req(0 <= nidx < d)
                vstack[nidx] = _NULL_MARK

        off_to_pc[off] = len(b.ops)
        op = ins.opname
        i += 1

        if op in ("RESUME", "NOP", "COPY_FREE_VARS"):
            continue

        elif op == "POP_TOP":
            _req(len(vstack) >= 1)
            vstack.pop()

        elif op == "PUSH_NULL":
            vstack.append(_NULL_MARK)

        elif op == "COPY":
            n = ins.arg
            _req(1 <= n <= len(vstack))
            item = vstack[-n]
            _req(is_pure_val(item))
            vstack.append(item)

        elif op == "SWAP":
            n = ins.arg
            _req(2 <= n <= len(vstack))
            vstack[-1], vstack[-n] = vstack[-n], vstack[-1]

        elif op == "LOAD_CONST":
            cidx = b.intern_const(ins.argval)
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_LOAD_CONST, ld, 0, 0, cidx)
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_LOAD_CONST, sr, 0, 0, cidx)
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op in ("LOAD_FAST", "LOAD_FAST_CHECK"):
            vstack.append(lreg(ins.arg))

        elif op == "LOAD_DEREF":
            _req(inline_depth == 0)
            cell_idx = ins.arg - code.co_nlocals - len(code.co_cellvars)
            _req(0 <= cell_idx < len(code.co_freevars) and cell_idx < 16)
            sr = sreg(len(vstack))
            b.emit(OVM_LOAD_DEREF, sr, cell_idx)
            reg_samples.pop(sr, None)
            vstack.append(sr)

        elif op == "STORE_FAST":
            _req(len(vstack) >= 1)
            val = vstack.pop()
            _req(is_pure_val(val))
            dst = lreg(ins.arg)
            protect_local(dst)
            if val != dst:
                b.emit(OVM_MOV, dst, val)
            if val in reg_samples:
                reg_samples[dst] = reg_samples[val]
            else:
                reg_samples.pop(dst, None)

        elif op == "LOAD_GLOBAL":
            gidx = b.intern_global(ins.argval)
            if ins.arg & 1:
                vstack.append(_NULL_MARK)
                sr = sreg(len(vstack))
                b.emit(OVM_LOAD_GLOBAL, sr, 0, 0, gidx)
                reg_samples.pop(sr, None)
                vstack.append(sr)
            elif (i < nins and insns[i].opname == "LOAD_ATTR" and
                  not (insns[i].arg & 1) and insns[i].offset not in targets):
                # Fuse LOAD_GLOBAL G + LOAD_ATTR A -> OVM_LOAD_GLOBAL_ATTR!
                attr_name = insns[i].argval
                nidx = b.intern_name(attr_name)
                _req(b.nattr_ics < OVM_MAX_ATTR_ICS)
                ic = b.nattr_ics
                b.nattr_ics += 1
                i += 1
                ld = can_fuse_store_fast(i)
                aux = (gidx & 0xFF) | ((nidx & 0xFF) << 8)
                if ld is not None:
                    protect_local(ld)
                    b.emit(OVM_LOAD_GLOBAL_ATTR, ld, 0, 0, aux, ic)
                    reg_samples.pop(ld, None)
                    i += 1
                else:
                    sr = sreg(len(vstack))
                    b.emit(OVM_LOAD_GLOBAL_ATTR, sr, 0, 0, aux, ic)
                    reg_samples.pop(sr, None)
                    vstack.append(sr)
            else:
                ld = can_fuse_store_fast(i)
                if ld is not None:
                    protect_local(ld)
                    b.emit(OVM_LOAD_GLOBAL, ld, 0, 0, gidx)
                    reg_samples.pop(ld, None)
                    i += 1
                else:
                    sr = sreg(len(vstack))
                    b.emit(OVM_LOAD_GLOBAL, sr, 0, 0, gidx)
                    reg_samples.pop(sr, None)
                    vstack.append(sr)

        elif op == "STORE_GLOBAL":
            _req(len(vstack) >= 1)
            val = vstack.pop()
            _req(is_pure_val(val))
            gidx = b.intern_global(ins.argval)
            b.emit(OVM_STORE_GLOBAL, 0, val, 0, gidx)

        elif op == "LOAD_ATTR":
            _req(len(vstack) >= 1)
            obj = vstack.pop()
            _req(is_pure_val(obj))
            attr_name = ins.argval
            nidx = b.intern_name(attr_name)
            if ins.arg & 1:
                rslot = sreg(len(vstack))
                if obj < stack_base or obj == rslot:
                    recv_reg = obj
                else:
                    b.emit(OVM_MOV, rslot, obj)
                    if obj in reg_samples:
                        reg_samples[rslot] = reg_samples[obj]
                    recv_reg = rslot
                vstack.append(_MethodMark(recv_reg, nidx, attr_name))
                vstack.append(_NULL_MARK)
            else:
                _req(b.nattr_ics < OVM_MAX_ATTR_ICS)
                ic = b.nattr_ics
                b.nattr_ics += 1
                attr_sample = _safe_sample_attr(reg_samples.get(obj), attr_name)
                ld = can_fuse_store_fast(i)
                if ld is not None:
                    protect_local(ld)
                    b.emit(OVM_LOAD_ATTR, ld, obj, 0, nidx, ic)
                    if attr_sample is not None:
                        reg_samples[ld] = attr_sample
                    else:
                        reg_samples.pop(ld, None)
                    i += 1
                elif (ret_jumps is not None and ret_dst != 255 and
                      i < nins and insns[i].opname == "RETURN_VALUE" and
                      insns[i].offset not in targets):
                    b.emit(OVM_LOAD_ATTR, ret_dst, obj, 0, nidx, ic)
                    ret_jumps.append(b.emit(OVM_JMP, 0, 0, 0, 0))
                    i += 1
                else:
                    sr = sreg(len(vstack))
                    b.emit(OVM_LOAD_ATTR, sr, obj, 0, nidx, ic)
                    if attr_sample is not None:
                        reg_samples[sr] = attr_sample
                    else:
                        reg_samples.pop(sr, None)
                    vstack.append(sr)

        elif op == "STORE_ATTR":
            _req(len(vstack) >= 2)
            obj = vstack.pop()
            val = vstack.pop()
            _req(is_pure_val(obj) and is_pure_val(val))
            nidx = b.intern_name(ins.argval)
            _req(b.nstore_ics < OVM_MAX_STORE_ICS)
            ic = b.nstore_ics
            b.nstore_ics += 1
            b.emit(OVM_STORE_ATTR, 0, obj, val, nidx, ic)

        elif op == "BINARY_OP":
            _req(len(vstack) >= 2)
            rhs = vstack.pop()
            lhs = vstack.pop()
            _req(is_pure_val(lhs) and is_pure_val(rhs))
            repr_s = ins.argrepr
            inplace = 1 if repr_s.endswith("=") else 0
            base_s = repr_s[:-1] if inplace else repr_s
            _req(base_s in _BINOP_MAP)
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_BINOP, ld, lhs, rhs, _BINOP_MAP[base_s], inplace)
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_BINOP, sr, lhs, rhs, _BINOP_MAP[base_s], inplace)
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op in ("UNARY_NOT", "UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT"):
            _req(len(vstack) >= 1)
            src = vstack.pop()
            _req(is_pure_val(src))
            sub = {"UNARY_NOT": 0, "UNARY_NEGATIVE": 1, "UNARY_POSITIVE": 2, "UNARY_INVERT": 3}[op]
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_UNARY, ld, src, 0, sub)
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_UNARY, sr, src, 0, sub)
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "COMPARE_OP":
            _req(len(vstack) >= 2)
            rhs = vstack.pop()
            lhs = vstack.pop()
            _req(is_pure_val(lhs) and is_pure_val(rhs))
            cmp_s = ins.argval
            _req(cmp_s in _CMP_MAP)
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_CMP, ld, lhs, rhs, _CMP_MAP[cmp_s])
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_CMP, sr, lhs, rhs, _CMP_MAP[cmp_s])
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "IS_OP":
            _req(len(vstack) >= 2)
            rhs = vstack.pop()
            lhs = vstack.pop()
            _req(is_pure_val(lhs) and is_pure_val(rhs))
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_CMP, ld, lhs, rhs, 7 if ins.arg else 6)
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_CMP, sr, lhs, rhs, 7 if ins.arg else 6)
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "CONTAINS_OP":
            _req(len(vstack) >= 2)
            rhs = vstack.pop()
            lhs = vstack.pop()
            _req(is_pure_val(lhs) and is_pure_val(rhs))
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_CMP, ld, lhs, rhs, 9 if ins.arg else 8)
                reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_CMP, sr, lhs, rhs, 9 if ins.arg else 8)
                reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "BINARY_SUBSCR":
            _req(len(vstack) >= 2)
            key = vstack.pop()
            cont = vstack.pop()
            _req(is_pure_val(cont) and is_pure_val(key))
            elem_sample = _dominant_seq_sample(reg_samples.get(cont))
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                b.emit(OVM_SUBSCR_GET, ld, cont, key)
                if elem_sample is not None:
                    reg_samples[ld] = elem_sample
                else:
                    reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_SUBSCR_GET, sr, cont, key)
                if elem_sample is not None:
                    reg_samples[sr] = elem_sample
                else:
                    reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "STORE_SUBSCR":
            _req(len(vstack) >= 3)
            key = vstack.pop()
            cont = vstack.pop()
            val = vstack.pop()
            _req(is_pure_val(cont) and is_pure_val(key) and is_pure_val(val))
            b.emit(OVM_SUBSCR_SET, val, cont, key)

        elif op == "BINARY_SLICE":
            _req(len(vstack) >= 3)
            stop = vstack.pop()
            start = vstack.pop()
            seq = vstack.pop()
            _req(is_pure_val(seq) and is_pure_val(start) and is_pure_val(stop))
            sr = sreg(len(vstack))
            b.emit(OVM_SLICE, sr, seq, start, stop)
            if seq in reg_samples:
                reg_samples[sr] = reg_samples[seq]
            vstack.append(sr)

        elif op in ("BUILD_LIST", "BUILD_TUPLE"):
            cnt = ins.arg
            _req(len(vstack) >= cnt)
            elems = [vstack.pop() for _ in range(cnt)][::-1]
            _req(all(is_pure_val(e) for e in elems))
            dst_r = sreg(len(vstack))
            if cnt == 0:
                base = dst_r
            elif cnt == 1 or all(elems[k] == elems[0] + k for k in range(cnt)):
                base = elems[0]
            else:
                base = max(dst_r + 1, max(elems) + 1)
                _req(base + cnt <= OVM_MAX_REGS)
                for k, e in enumerate(elems):
                    b.emit(OVM_MOV, base + k, e)
            b.emit(OVM_BUILD_LIST if op == "BUILD_LIST" else OVM_BUILD_TUPLE, dst_r, base, 0, cnt)
            reg_samples.pop(dst_r, None)
            vstack.append(dst_r)

        elif op == "BUILD_MAP":
            _req(ins.arg == 0)
            sr = sreg(len(vstack))
            b.emit(OVM_BUILD_MAP, sr)
            reg_samples.pop(sr, None)
            vstack.append(sr)

        elif op == "BUILD_CONST_KEY_MAP":
            cnt = ins.arg
            _req(cnt >= 1 and len(vstack) >= cnt + 1)
            keys_r = vstack.pop()
            vals = [vstack.pop() for _ in range(cnt)][::-1]
            _req(is_pure_val(keys_r) and all(is_pure_val(v) for v in vals))
            dst_r = sreg(len(vstack))
            if cnt == 1 or all(vals[k] == vals[0] + k for k in range(cnt)):
                base = vals[0]
            else:
                base = max(dst_r + 1, keys_r + 1, max(vals) + 1)
                _req(base + cnt <= OVM_MAX_REGS)
                for k, v in enumerate(vals):
                    b.emit(OVM_MOV, base + k, v)
            b.emit(OVM_BUILD_CONST_KEY_MAP, dst_r, keys_r, base, cnt)
            reg_samples.pop(dst_r, None)
            vstack.append(dst_r)

        elif op == "MAP_ADD":
            _req(len(vstack) >= 2 + ins.arg)
            val = vstack.pop()
            key = vstack.pop()
            dreg = vstack[-ins.arg]
            _req(is_pure_val(val) and is_pure_val(key) and is_pure_val(dreg))
            b.emit(OVM_MAP_ADD, dreg, key, val)

        elif op == "LIST_APPEND":
            _req(len(vstack) >= 1 + ins.arg)
            val = vstack.pop()
            lreg = vstack[-ins.arg]
            _req(is_pure_val(val) and is_pure_val(lreg))
            b.emit(OVM_LIST_APPEND, lreg, val)

        elif op == "UNPACK_SEQUENCE":
            cnt = ins.arg
            _req(cnt >= 1 and len(vstack) >= 1)
            seq = vstack.pop()
            _req(is_pure_val(seq))
            base = max(sreg(len(vstack)), seq + 1)
            _req(base + cnt <= OVM_MAX_REGS)
            b.emit(OVM_UNPACK, base, seq, 0, cnt)
            for k in range(cnt - 1, -1, -1):
                vstack.append(base + k)

        elif op == "GET_ITER":
            _req(allow_loops and len(vstack) >= 1)
            seq = vstack.pop()
            _req(is_pure_val(seq))
            slot = len(iter_slot_at[off])
            _req(slot < OVM_MAX_ITERS)
            b.emit(OVM_FOR_INIT, slot, seq)
            elem_sample = _dominant_seq_sample(reg_samples.get(seq))
            vstack.append(_IterMark(slot, elem_sample))

        elif op == "FOR_ITER":
            _req(allow_loops and len(vstack) >= 1 and isinstance(vstack[-1], _IterMark))
            im = vstack[-1]
            slot = im.slot
            ld = can_fuse_store_fast(i)
            if ld is not None:
                protect_local(ld)
                pc = b.emit(OVM_FOR_NEXT, ld, slot, 0, 0)
                patches.append((pc, ins.argval))
                if im.elem_sample is not None:
                    reg_samples[ld] = im.elem_sample
                else:
                    reg_samples.pop(ld, None)
                i += 1
            else:
                sr = sreg(len(vstack))
                pc = b.emit(OVM_FOR_NEXT, sr, slot, 0, 0)
                patches.append((pc, ins.argval))
                if im.elem_sample is not None:
                    reg_samples[sr] = im.elem_sample
                else:
                    reg_samples.pop(sr, None)
                vstack.append(sr)

        elif op == "END_FOR":
            _req(allow_loops and len(vstack) >= 1 and isinstance(vstack[-1], _IterMark))
            vstack.pop()

        elif op in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            canonicalize_stack(ins.argval)
            pc = b.emit(OVM_JMP, 0, 0, 0, 0)
            patches.append((pc, ins.argval))

        elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE",
                    "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
            _req(len(vstack) >= 1)
            cond = vstack.pop()
            _req(is_pure_val(cond))
            c_reg = cond
            if len(vstack) > 0:
                if stack_base <= c_reg < stack_base + len(vstack):
                    c_reg = sreg(len(vstack))
                    b.emit(OVM_MOV, c_reg, cond)
                canonicalize_stack(ins.argval)
            else:
                record_join_nulls(ins.argval)
            j_op = {
                "POP_JUMP_IF_FALSE": OVM_JMP_FALSE,
                "POP_JUMP_IF_TRUE": OVM_JMP_TRUE,
                "POP_JUMP_IF_NONE": OVM_JMP_NONE,
                "POP_JUMP_IF_NOT_NONE": OVM_JMP_NOT_NONE,
            }[op]
            pc = b.emit(j_op, 0, c_reg, 0, 0)
            patches.append((pc, ins.argval))

        elif op == "CALL":
            argc = ins.arg
            _req(argc <= 8 and len(vstack) >= argc + 2)
            arg_regs = [vstack.pop() for _ in range(argc)][::-1]
            _req(all(is_pure_val(r) for r in arg_regs))
            slot_b = vstack.pop()
            slot_a = vstack.pop()
            discard = (i < nins and insns[i].opname == "POP_TOP" and insns[i].offset not in targets)
            fused_dst = None if discard else can_fuse_store_fast(i)
            if discard:
                dst_slot = 255
                i += 1
            elif fused_dst is not None:
                dst_slot = fused_dst
                protect_local(dst_slot)
                i += 1
            else:
                dst_slot = sreg(len(vstack))

            if isinstance(slot_a, _MethodMark) and slot_b is _NULL_MARK:
                recv = slot_a.recv
                name_idx = slot_a.name_idx
                if not try_inline_method(recv, slot_a.name_str, arg_regs, dst_slot):
                    if argc == 0:
                        arg_base = 0
                    elif argc == 1 or all(arg_regs[k] == arg_regs[0] + k for k in range(argc)):
                        arg_base = arg_regs[0]
                    else:
                        arg_base = max(sreg(len(vstack) + 1), recv + 1, max(arg_regs) + 1)
                        _req(arg_base + argc <= OVM_MAX_REGS)
                        for k, ar in enumerate(arg_regs):
                            b.emit(OVM_MOV, arg_base + k, ar)
                    _req(b.nmethod_ics < OVM_MAX_METHOD_ICS)
                    ic = b.nmethod_ics
                    b.nmethod_ics += 1
                    b.emit(OVM_CALL_METHOD, dst_slot, recv, arg_base,
                           (argc & 0xFF) | ((name_idx & 0xFF) << 8), ic)
            elif slot_a is _NULL_MARK and is_pure_val(slot_b):
                fn_reg = slot_b
                if argc == 0:
                    arg_base = 0
                elif argc == 1 or all(arg_regs[k] == arg_regs[0] + k for k in range(argc)):
                    arg_base = arg_regs[0]
                else:
                    arg_base = max(sreg(len(vstack) + 1), fn_reg + 1, max(arg_regs) + 1)
                    _req(arg_base + argc <= OVM_MAX_REGS)
                    for k, ar in enumerate(arg_regs):
                        b.emit(OVM_MOV, arg_base + k, ar)
                _req(b.ncall_ics < OVM_MAX_CALL_ICS)
                ic = b.ncall_ics
                b.ncall_ics += 1
                b.emit(OVM_CALL_FUNC, dst_slot, fn_reg, arg_base, argc, ic)
            else:
                raise _Decline

            if dst_slot != 255:
                reg_samples.pop(dst_slot, None)
            if not discard and fused_dst is None:
                vstack.append(dst_slot)

        elif op == "RETURN_VALUE":
            _req(len(vstack) >= 1)
            val = vstack.pop()
            _req(is_pure_val(val))
            if ret_jumps is not None:
                if ret_dst != 255 and val != ret_dst:
                    b.emit(OVM_MOV, ret_dst, val)
                ret_jumps.append(b.emit(OVM_JMP, 0, 0, 0, 0))
            else:
                b.emit(OVM_RETURN, 0, val)

        elif op == "RETURN_CONST":
            cidx = b.intern_const(ins.argval)
            if ret_jumps is not None:
                if ret_dst != 255:
                    b.emit(OVM_LOAD_CONST, ret_dst, 0, 0, cidx)
                ret_jumps.append(b.emit(OVM_JMP, 0, 0, 0, 0))
            else:
                sr = sreg(len(vstack))
                b.emit(OVM_LOAD_CONST, sr, 0, 0, cidx)
                b.emit(OVM_RETURN, 0, sr)

        elif op == "LOAD_ASSERTION_ERROR":
            vstack.append(_ASSERT_MARK)

        elif op == "RAISE_VARARGS":
            _req(ins.arg == 1 and len(vstack) >= 1)
            exc = vstack.pop()
            if exc is _ASSERT_MARK:
                b.emit(OVM_RAISE_ASSERT)
            elif is_pure_val(exc):
                b.emit(OVM_RAISE, 0, exc)
            else:
                raise _Decline

        else:
            raise _Decline

    for op_idx, tgt_off in patches:
        _req(tgt_off in off_to_pc)
        b.ops[op_idx][4] = off_to_pc[tgt_off]


def compile_object_vm(code, globals_dict, builtins_dict, sample_args=None):
    """Compile a CPython 3.12 code object into a Guarded Object-Method VM capsule, or return None."""
    if sys.version_info[:2] != (3, 12) or not hasattr(hook, "_make_object_vm"):
        return None
    if (code.co_argcount > 8 or code.co_kwonlyargcount != 0 or
            len(code.co_freevars) > 16 or code.co_cellvars or
            code.co_exceptiontable or
            (code.co_flags & _BAD_FLAGS) or
            len(code.co_code) > 2048 or
            code.co_nlocals > 28):
        return None
    if type(globals_dict) is not dict or type(builtins_dict) is not dict:
        return None

    try:
        return _compile_inner(code, globals_dict, builtins_dict, sample_args)
    except (_Decline, IndexError, KeyError, ValueError):
        return None


def _compile_inner(code, globals_dict, builtins_dict, sample_args):
    b = _Builder(globals_dict, builtins_dict)
    nlocals = code.co_nlocals
    local_map = list(range(nlocals))
    reg_samples: dict[int, object] = {}
    if sample_args:
        for k, a in enumerate(sample_args):
            if k < nlocals and a is not None:
                reg_samples[k] = a

    _lower_code(
        b,
        code,
        local_map=local_map,
        stack_base=nlocals,
        allow_loops=True,
        ret_dst=None,
        ret_jumps=None,
        reg_samples=reg_samples,
        inline_depth=0,
        active_codes={code},
    )

    # Jump-threading peephole: thread JMP / conditional JMP / GUARD_METHOD targets through OVM_JMP chains
    n_ops = len(b.ops)
    for o in b.ops:
        op_code = o[0]
        if op_code in (OVM_JMP, OVM_JMP_FALSE, OVM_JMP_TRUE, OVM_JMP_NONE,
                       OVM_JMP_NOT_NONE, OVM_FOR_NEXT, OVM_GUARD_METHOD):
            tgt = o[4]
            hops = 0
            while tgt < n_ops and b.ops[tgt][0] == OVM_JMP and hops < 8:
                nxt = b.ops[tgt][4]
                if nxt == tgt:
                    break
                tgt = nxt
                hops += 1
            o[4] = tgt

    used_regs = nlocals
    for o in b.ops:
        op_code, dst, a, reg_b, aux, extra = o
        if op_code in (OVM_CALL_METHOD, OVM_CALL_FUNC):
            if dst != 255:
                used_regs = max(used_regs, dst + 1)
            used_regs = max(used_regs, a + 1)
            argc = (aux & 0xFF) if op_code == OVM_CALL_METHOD else aux
            if argc > 0:
                used_regs = max(used_regs, reg_b + argc)
        elif op_code in (OVM_BUILD_LIST, OVM_BUILD_TUPLE):
            used_regs = max(used_regs, dst + 1, (a + aux) if aux > 0 else 0)
        elif op_code == OVM_BUILD_CONST_KEY_MAP:
            used_regs = max(used_regs, dst + 1, a + 1, reg_b + aux)
        elif op_code == OVM_UNPACK:
            used_regs = max(used_regs, a + 1, dst + aux)
        elif op_code == OVM_SLICE:
            used_regs = max(used_regs, dst + 1, a + 1, reg_b + 1, aux + 1)
        elif op_code in (OVM_FOR_INIT, OVM_FOR_NEXT):
            used_regs = max(used_regs, (a if op_code == OVM_FOR_INIT else dst) + 1)
        elif op_code in (OVM_JMP, OVM_RAISE_ASSERT):
            pass
        elif op_code in (OVM_JMP_FALSE, OVM_JMP_TRUE, OVM_JMP_NONE, OVM_JMP_NOT_NONE,
                         OVM_RETURN, OVM_RAISE, OVM_STORE_GLOBAL):
            used_regs = max(used_regs, a + 1)
        elif op_code in (OVM_LOAD_CONST, OVM_LOAD_GLOBAL, OVM_LOAD_GLOBAL_ATTR,
                         OVM_LOAD_DEREF, OVM_GUARD_METHOD, OVM_BUILD_MAP):
            used_regs = max(used_regs, dst + 1)
        elif op_code in (OVM_MOV, OVM_LOAD_ATTR, OVM_UNARY, OVM_LIST_APPEND):
            used_regs = max(used_regs, dst + 1, a + 1)
        elif op_code == OVM_STORE_ATTR:
            used_regs = max(used_regs, a + 1, reg_b + 1)
        else:
            used_regs = max(used_regs, dst + 1, a + 1, reg_b + 1)

    _req(used_regs <= OVM_MAX_REGS)
    ops_bytes = b"".join(struct.pack("<BBBBHH", *o) for o in b.ops)
    return hook._make_object_vm(
        ops_bytes,
        tuple(b.consts),
        tuple(b.names),
        tuple(b.global_names),
        globals_dict,
        builtins_dict,
        code.co_argcount,
        used_regs,
        b.max_iters,
        b.nattr_ics,
        b.nstore_ics,
        b.nmethod_ics,
        b.ncall_ics,
        tuple(b.inline_guards),
    )
