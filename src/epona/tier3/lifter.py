"""CPython 3.11-3.15 bytecode -> Typed CFG/SSA IR lifter.

Works directly on any `types.CodeType` without requiring source files, decorators, or type annotations.
Supports:
  - Numeric arithmetic (`int` overflow-checked i64, `float` f64, `bool`, bitwise, floor-div/mod, pow)
  - Control flow (`if`/`elif`/`else`, `while`, `for`, `break`, `continue`, early `return`)
  - Iterators (`range`, `list`, `tuple`, `bytes`, `bytearray`, ASCII `str`, `zip`, `enumerate`, fresh lists)
  - PEP 709 inlined list comprehensions & fresh local arrays (`[0] * n`, `arr[i] = v`, `arr.append(v)`)
  - Static tuple construction/unpacking/returns (`a, b = b, a + b`, `return h, s, v`)
  - Full `math.*` scalar functions + builtins (`len`, `abs`, `min`, `max`, `sum`, `int`, `float`, `ord`)
  - Self-recursion with recursion-depth guard
Enforces strict semantic soundness: any unsupported opcode, dynamic call, or externally-observable
side effect raises `LiftError` with a diagnostic reason.
"""

from __future__ import annotations

import builtins
import math
import sys
import types
from _struct import Struct

from epona.native_loader import BUILTIN_RANGE
from epona.tier3.bytecode_frontend import (
    CALL_NULL_BEFORE_CALLABLE,
    END_FOR_POPS,
    FOR_ITER_POPS_ON_EXIT,
    ITER_STACK_SLOTS,
    POP_ITER_POPS,
    NormInst,
    check_code_static_eligibility,
    normalize_bytecode,
)
from epona.tier3.ir import IRBlock, IRFunction, IRInst, IRSlot, IRTerminator
from epona.tier3.types import TypeKind, promote_numeric


class LiftError(Exception):
    """Raised when a code object cannot be safely specialized into Typed IR."""

    def __init__(self, message: str, *, stable: bool = True, category: str = "observed_type") -> None:
        super().__init__(message)
        self.stable = stable
        self.category = category


class _Val:
    __slots__ = ()

    def _key(self):
        return tuple(getattr(self, s) for s in self.__slots__)

    def __eq__(self, other: object) -> bool:
        return type(other) is type(self) and self._key() == other._key()

    def __hash__(self) -> int:
        return hash((type(self), self._key()))

    def __repr__(self) -> str:
        fields = ", ".join(f"{s}={getattr(self, s)!r}" for s in self.__slots__)
        return f"{type(self).__name__}({fields})"


class _Null(_Val):
    __slots__ = ()


class _IterExtra(_Val):
    __slots__ = ()


class _DeadForVal(_Val):
    __slots__ = ()


class _SavedLocal(_Val):
    __slots__ = ()


class _Reg(_Val):
    __slots__ = ("reg", "ty", "is_char", "param_idx")

    def __init__(self, reg: int, ty: TypeKind, is_char: bool = False, param_idx: int | None = None) -> None:
        self.reg = reg
        self.ty = ty
        self.is_char = is_char
        self.param_idx = param_idx


class _BuiltinRef(_Val):
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class _ModuleRef(_Val):
    __slots__ = ("name", "mod")

    def __init__(self, name: str, mod: Any) -> None:
        self.name = name
        self.mod = mod


class _MathFnRef(_Val):
    __slots__ = ("name",)

    def __init__(self, name: str) -> None:
        self.name = name


class _SelfFnRef(_Val):
    __slots__ = ()


class _FreshListRef(_Val):
    __slots__ = ("slot_id",)

    def __init__(self, slot_id: int) -> None:
        self.slot_id = slot_id


class _SingletonListVal(_Val):
    __slots__ = ("elem",)

    def __init__(self, elem: _Reg) -> None:
        self.elem = elem


class _BoundListMethodRef(_Val):
    __slots__ = ("slot_id", "method")

    def __init__(self, slot_id: int, method: str) -> None:
        self.slot_id = slot_id
        self.method = method


class _SliceVal(_Val):
    __slots__ = ("start", "stop", "step")

    def __init__(self, start: Any, stop: Any, step: Any) -> None:
        self.start = start
        self.stop = stop
        self.step = step


class _FreshListRevPrefixVal(_Val):
    __slots__ = ("slot_id", "k_reg")

    def __init__(self, slot_id: int, k_reg: int) -> None:
        self.slot_id = slot_id
        self.k_reg = k_reg


class _RangeVal(_Val):
    __slots__ = ("start_reg", "stop_reg", "step_reg")

    def __init__(self, start_reg: int, stop_reg: int, step_reg: int) -> None:
        self.start_reg = start_reg
        self.stop_reg = stop_reg
        self.step_reg = step_reg


class _ZipVal(_Val):
    __slots__ = ("left_src", "right_src")

    def __init__(self, left_src: Any, right_src: Any) -> None:
        self.left_src = left_src
        self.right_src = right_src


class _EnumVal(_Val):
    __slots__ = ("src", "start_reg")

    def __init__(self, src: Any, start_reg: int) -> None:
        self.src = src
        self.start_reg = start_reg


class _IterState(_Val):
    __slots__ = (
        "iter_id", "kind", "idx_slot", "stop_slot", "step_slot",
        "src_reg", "src_ty", "src2_reg", "src2_ty",
    )

    def __init__(
        self,
        iter_id: int,
        kind: str,
        idx_slot: int,
        stop_slot: int,
        step_slot: int | None,
        src_reg: int | None,
        src_ty: TypeKind,
        src2_reg: int | None = None,
        src2_ty: TypeKind = TypeKind.UNKNOWN,
    ) -> None:
        self.iter_id = iter_id
        self.kind = kind
        self.idx_slot = idx_slot
        self.stop_slot = stop_slot
        self.step_slot = step_slot
        self.src_reg = src_reg
        self.src_ty = src_ty
        self.src2_reg = src2_reg
        self.src2_ty = src2_ty


class _RecordSource(_Val):
    __slots__ = ("data",)

    def __init__(self, data=None):
        self.data = data


_FIELD_WIDTH = {"b": 1, "B": 1, "h": 2, "H": 2, "i": 4, "I": 4, "f": 4, "d": 8}


def _record_layout(code, cells):
    """One exact immutable built-in receiver, no dynamic attribute protocol."""
    records = [i for i, v in enumerate(cells.values()) if type(v) is Struct]
    buffers = [i for i, v in enumerate(cells.values()) if type(v) is bytes]
    if len(records) != 1 or len(buffers) > 1:
        raise LiftError("need one fixed-width record layout")
    record = cells[code.co_freevars[records[0]]]
    fmt = record.format
    if (not 2 <= len(fmt) <= 9 or fmt[0] not in "<>" or any(k not in _FIELD_WIDTH for k in fmt[1:])
            or record.size != sum(_FIELD_WIDTH[k] for k in fmt[1:])):
        raise LiftError("unsupported numeric field layout")
    return Struct, fmt, records[0], buffers[0] if buffers else -1


class _TupleVal(_Val):
    """An immutable SSA snapshot, never a reference to a mutable local slot."""
    __slots__ = ("items", "kind", "keys")

    def __init__(self, items, kind="tuple", keys=()):
        self.items = items
        self.kind = kind
        self.keys = keys


class _Keys(_Val):
    __slots__ = ("value",)

    def __init__(self, value):
        self.value = value


def _scalar(value):
    return isinstance(value, _Reg) and value.ty.is_numeric and not value.is_char


def _product(value):
    return (isinstance(value, _TupleVal) and 0 < len(value.items) <= 8
            and all(_scalar(item) for item in value.items))


def _integer_bounds(block, value):
    """Bound a short SSA chain. Unknown slots or possible overflow lose precision."""
    if not _scalar(value) or value.ty != TypeKind.I64:
        return None
    known = {}
    for inst in block.insts[-128:]:
        if inst.op == "const_i64":
            known[inst.dst] = inst.args[0], inst.args[0]
        elif inst.op == "record_field" and inst.ty == TypeKind.I64:
            field = inst.attrs["format"]
            limit = 1 << (8 * _FIELD_WIDTH[field])
            known[inst.dst] = (0, limit - 1) if field.isupper() else (-limit // 2, limit // 2 - 1)
        elif inst.op == "i64_bitand":
            # Masking any signed integer with a nonnegative mask bounds the result.
            for operand in inst.args:
                interval = known.get(operand)
                if interval and interval[0] >= 0:
                    known[inst.dst] = 0, interval[1]
        elif inst.op in ("i64_add", "i64_sub", "i64_mul"):
            x, y = (known.get(r) for r in inst.args)
            if x is None or y is None:
                continue
            if inst.op == "i64_add":
                lo, hi = x[0] + y[0], x[1] + y[1]
            elif inst.op == "i64_sub":
                lo, hi = x[0] - y[1], x[1] - y[0]
            else:
                products = [a * b for a in x for b in y]
                lo, hi = min(products), max(products)
            if -(1 << 63) <= lo <= hi < (1 << 63):
                known[inst.dst] = lo, hi
    return known.get(value.reg)


_SUPPORTED_BUILTINS = {
    "range",
    "bool",
    "list",
    "len",
    "abs",
    "min",
    "max",
    "sum",
    "int",
    "float",
    "ord",
    "zip",
    "enumerate",
}

_SUPPORTED_MATH_UNARY = {
    "sqrt",
    "sin",
    "cos",
    "tan",
    "asin",
    "acos",
    "atan",
    "exp",
    "log",
    "log2",
    "log10",
    "fabs",
    "floor",
    "ceil",
    "radians",
    "degrees",
}

_SUPPORTED_MATH_BINARY = {"hypot", "atan2"}

_SUPPORTED_MATH_FUNCS = _SUPPORTED_MATH_UNARY | _SUPPORTED_MATH_BINARY

_BINOP_MAP = {
    "+": "add",
    "+=": "add",
    "-": "sub",
    "-=": "sub",
    "*": "mul",
    "*=": "mul",
    "/": "truediv",
    "/=": "truediv",
    "//": "floordiv",
    "//=": "floordiv",
    "%": "mod",
    "%=": "mod",
    "&": "bitand",
    "&=": "bitand",
    "|": "bitor",
    "|=": "bitor",
    "^": "bitxor",
    "^=": "bitxor",
    "<<": "lshift",
    "<<=": "lshift",
    ">>": "rshift",
    ">>=": "rshift",
    "**": "pow",
    "**=": "pow",
}

_CMP_MAP = {
    "<": "lt",
    "<=": "le",
    "==": "eq",
    "!=": "ne",
    ">": "gt",
    ">=": "ge",
}


class _MergeSlotRef(_Val):
    __slots__ = ("slot_id", "ty", "is_char")

    def __init__(self, slot_id: int, ty: TypeKind, is_char: bool = False) -> None:
        self.slot_id = slot_id
        self.ty = ty
        self.is_char = is_char


def _find_reachable_blocks(
    insts: list[NormInst],
) -> tuple[dict[int, int], dict[int, int], list[list[NormInst]], list[int]]:
    by_off = {ins.offset: idx for idx, ins in enumerate(insts) if ins.offset >= 0}
    jump_ops = {
        "JUMP_FORWARD",
        "JUMP_BACKWARD",
        "JUMP_BACKWARD_NO_INTERRUPT",
        "POP_JUMP_IF_FALSE",
        "POP_JUMP_IF_TRUE",
        "POP_JUMP_IF_NONE",
        "POP_JUMP_IF_NOT_NONE",
        "FOR_ITER",
    }
    term_ops = jump_ops | {"RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS", "RERAISE"}

    visited_idx: set[int] = set()
    leaders: set[int] = {0}
    queue = [0]
    while queue:
        idx = queue.pop()
        if idx in visited_idx or idx >= len(insts):
            continue
        visited_idx.add(idx)
        ins = insts[idx]
        op = ins.opname
        if op in ("RETURN_VALUE", "RETURN_CONST", "RAISE_VARARGS", "RERAISE"):
            continue
        if op in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            tgt = by_off[ins.argval]
            leaders.add(tgt)
            queue.append(tgt)
            continue
        if op in (
            "POP_JUMP_IF_FALSE",
            "POP_JUMP_IF_TRUE",
            "POP_JUMP_IF_NONE",
            "POP_JUMP_IF_NOT_NONE",
            "FOR_ITER",
        ):
            tgt = by_off[ins.argval]
            leaders.add(tgt)
            queue.append(tgt)
            if idx + 1 < len(insts):
                leaders.add(idx + 1)
                queue.append(idx + 1)
            continue
        if idx + 1 < len(insts):
            queue.append(idx + 1)

    sorted_leaders = sorted(i for i in leaders if i in visited_idx)
    leader_set = set(sorted_leaders)
    off_to_bid: dict[int, int] = {}
    idx_to_bid: dict[int, int] = {}
    blocks_raw: list[list[NormInst]] = []
    block_end_idx: list[int] = []

    for bid, start_idx in enumerate(sorted_leaders):
        if insts[start_idx].offset >= 0:
            off_to_bid[insts[start_idx].offset] = bid
        idx_to_bid[start_idx] = bid
        chunk: list[NormInst] = []
        i = start_idx
        last_i = start_idx
        while i < len(insts) and i in visited_idx:
            if i != start_idx and i in leader_set:
                break
            chunk.append(insts[i])
            last_i = i
            if insts[i].opname in term_ops:
                break
            i += 1
        blocks_raw.append(chunk)
        block_end_idx.append(last_i)

    return off_to_bid, idx_to_bid, blocks_raw, block_end_idx


_INLINE_OPS = frozenset({
    "RESUME", "NOP", "CACHE", "PRECALL", "LOAD_FAST", "STORE_FAST", "LOAD_CONST",
    "LOAD_GLOBAL", "PUSH_NULL", "CALL", "RETURN_VALUE", "RETURN_CONST", "BINARY_OP",
    "UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT", "BUILD_TUPLE", "BUILD_LIST",
    "BUILD_CONST_KEY_MAP", "UNPACK_SEQUENCE", "BINARY_SUBSCR", "COPY", "SWAP",
})


def _inline_body(ir, fn, arguments, namespace, builtin_namespace):
    """Only straight-line, positional helpers. All nested calls share one budget."""
    code = fn.__code__
    if (ir.inlined_calls >= 4 or len(code.co_code) > 128 or code.co_freevars
            or code.co_cellvars or code.co_kwonlyargcount or code.co_exceptiontable
            or code.co_flags & (0x20 | 0x80 | 0x100 | 0x200 | 0x04 | 0x08)
            or len(arguments) != code.co_argcount
            or not all(_scalar(a) or _product(a) for a in arguments)
            or (code.co_names and (fn.__globals__ is not namespace or fn.__builtins__ is not builtin_namespace))):
        raise LiftError("callee exceeds straight-line inlining budget")
    body = normalize_bytecode(code)
    if not body or any(i.opname not in _INLINE_OPS for i in body):
        raise LiftError("unsupported control flow in scalar helper")
    ir.dependencies.append((fn, None, code))
    ir.lift_assumptions.append(("fn_code", fn, None, code))
    ir.lift_assumptions.append(("fn_globals", fn, None, fn.__globals__))
    ir.inlined_calls += 1
    ir.virtual_objects.update(a.kind for a in arguments if _product(a))
    if code.co_names:
        ir.virtual_objects.add("call")
    return body


def _verify_products(ir):
    """Check lifetime and identity at the outer boundary, before optimization.

    Follow slot aliases backwards, including the zero-trip definitions. Only
    fresh arithmetic or a canonical small integer may cross this boundary.
    """
    if (ir.is_recursive or not ir.has_loop or not (ir.return_type.is_numeric or ir.return_tuple_types)
            or any(s.is_fresh_list for s in ir.slots.values())):
        raise LiftError("region requires a scalar computation without escaping containers")
    from epona.tier3.prepared import _original_builtin

    for kind, owner, name, value in ir.lift_assumptions:
        if kind == "dict_val" and type(value) is not types.FunctionType and not _original_builtin(name, value):
            raise LiftError("noncanonical global in product region")
        if kind == "cell" and ir.record_layout and (type(value) is bytes or type(value) is Struct):
            continue
        if kind == "cell" and type(value) is not types.FunctionType:
            raise LiftError("unverified captured value in product region")
    producers = {}
    writes = {}
    pending = []
    overwritten = set()
    entry = ir.blocks[ir.entry_block]
    if ir.record_layout and entry.term.op == "jump" and any(i.op == "record_length" for i in entry.insts):
        # record_length deopts on empty input, so this header must enter the
        # body at least once. Dead initial accumulator identities cannot escape.
        header = ir.blocks[entry.term.targets[0]]
        if header.term.op == "branch" and any(i.op == "record_field" for i in header.insts):
            body = ir.blocks[header.term.targets[0]]
            overwritten = {i.args[0] for i in body.insts if i.op == "store_slot"}
    returned = set()
    for block in ir.blocks.values():
        if block.term.op == "return":
            outputs = block.term.ret_regs or (block.term.ret_reg,)
            if not outputs or len(outputs) != (len(ir.return_tuple_types) or 1):
                raise LiftError("inconsistent region result shape")
            returned.update(outputs)
            pending.extend(outputs)
        for inst in block.insts:
            if inst.dst is not None:
                producers[inst.dst] = inst
            if inst.op == "store_slot" and not (block is entry and inst.args[0] in overwritten):
                writes.setdefault(inst.args[0], []).append(inst.args[1])
            if inst.op not in {
                "const_i64", "const_f64", "const_bool", "const_none", "load_slot", "store_slot",
                "i64_add", "i64_sub", "i64_mul", "i64_neg", "i64_floordiv", "i64_mod",
                "i64_bitand", "i64_bitor", "i64_bitxor", "i64_invert", "i64_min", "i64_max",
                "f64_add", "f64_sub", "f64_mul", "f64_div", "f64_neg",
                "i64_to_bool", "f64_to_bool", "bool_not",
                "i64_lt", "i64_le", "i64_eq", "i64_ne", "i64_gt", "i64_ge",
                "f64_lt", "f64_le", "f64_eq", "f64_ne", "f64_gt", "f64_ge",
                "range_init", "range_has_next", "range_next", "seq_len", "seq_has_next",
                "seq_next", "zip_next_0", "zip_next_1", "enum_next_cnt", "record_length", "record_field",
            }:
                raise LiftError("unsupported arithmetic in product region")
    seen = set()
    while pending:
        r = pending.pop()
        inst = producers[r]
        if inst.op == "const_i64" and -5 <= inst.args[0] <= 256:
            continue
        if r in seen:
            raise LiftError("shared result identity or cyclic alias")
        seen.add(r)
        if inst.op == "load_slot":
            sid = inst.args[0]
            if r not in returned or ir.slots[sid].is_param or sid not in writes:
                raise LiftError("result may preserve argument identity")
            pending.extend(writes[sid])
        elif inst.op not in ("i64_add", "i64_sub", "i64_mul", "i64_bitand", "i64_bitor",
                             "i64_bitxor", "f64_add", "f64_sub", "f64_mul", "f64_div"):
            raise LiftError("result may preserve boxed identity")


def _prove_lookup_return(raw, start):
    """Prove that a subscript result is returned unchanged along one path."""
    prefix = raw[start:start + 4]
    if tuple(i.opname for i in prefix) != ("LOAD_FAST", "LOAD_ATTR", "LOAD_FAST", "BINARY_SUBSCR"):
        return None
    receiver, field, key, _ = prefix
    if receiver.arg != 0 or field.push_null or type(field.argval) is not str or key.arg != 1:
        return None
    offsets = {ins.offset: i for i, ins in enumerate(raw) if ins.offset >= 0}
    aliases: set[int] = set()
    depth = 1
    tests = []
    i = start + 4
    while i < len(raw):
        ins = raw[i]
        if ins.opname == "RETURN_VALUE" and depth == 1:
            return field.argval, tests
        if ins.opname == "NOP":
            pass
        elif ins.opname == "COPY" and 0 < ins.arg <= depth:
            depth += 1
        elif ins.opname == "STORE_FAST" and depth and ins.arg >= 2:
            aliases.add(ins.arg)
            depth -= 1
        elif ins.opname == "LOAD_FAST" and ins.arg in aliases:
            depth += 1
        elif ins.opname == "IS_OP" and depth == 2 and ins.arg in (0, 1) and i + 1 < len(raw):
            # Every operand on this stack is the identical boxed result.
            branch = raw[i + 1]
            if branch.opname not in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                return None
            take_jump = (ins.arg == 0) == (branch.opname == "POP_JUMP_IF_TRUE")
            target = offsets.get(branch.argval, -1) if take_jump else i + 2
            if target <= i + 1:
                return None
            i, depth = target, 0
            continue
        elif ins.opname == "LOAD_GLOBAL" and ins.argval == "isinstance" and ins.push_null and depth == 0:
            sequence = raw[i + 1:i + 5]
            if len(tests) >= 8 or tuple(part.opname for part in sequence) != (
                    "LOAD_FAST", "LOAD_GLOBAL", "CALL", "POP_JUMP_IF_FALSE"):
                return None
            arg, cls, call, branch = sequence
            target = offsets.get(branch.argval, -1)
            if arg.arg not in aliases or cls.push_null or type(cls.argval) is not str or \
                    call.arg != 2 or target <= i + 4:
                return None
            tests.append(cls.argval)
            i = target
            continue
        else:
            return None
        i += 1
    return None


def lift_guarded_lookup(code: types.CodeType) -> IRFunction | None:
    """Lift complete boxed lookup paths. Other paths exit before Python effects."""
    raw = normalize_bytecode(code)
    if len(raw) < 6 or raw[0].opname != "NOP":
        return None
    direct = _prove_lookup_return(raw, 1)
    cache = None
    if direct is None:
        prefix = raw[1:14]
        if tuple(ins.opname for ins in prefix) != (
            "LOAD_FAST", "LOAD_ATTR", "LOAD_ATTR", "LOAD_FAST", "LOAD_GLOBAL", "CALL", "STORE_FAST",
            "LOAD_FAST", "LOAD_GLOBAL", "IS_OP", "POP_JUMP_IF_FALSE", "LOAD_FAST", "RETURN_VALUE",
        ):
            return None
        receiver, field, method, key, default, call, store, load, default_again, test, branch, returned, ret = prefix
        if (receiver.arg != 0 or field.push_null or method.argval != "get" or not method.push_null or
                key.arg != 1 or call.arg != 2 or default.push_null or default_again.push_null or
                default.argval != default_again.argval or store.arg < 2 or load.arg != store.arg or
                returned.arg != store.arg or test.arg != 1 or branch.argval <= ret.offset):
            return None
        cache = (field.argval, default.argval)
        miss = next((i for i in range(14, len(raw)) if raw[i].offset == branch.argval), len(raw))
        direct = _prove_lookup_return(raw, miss)

    params = [IRSlot(i, code.co_varnames[i], TypeKind.OBJECT, is_param=True) for i in range(2)]
    entry = IRBlock(0)
    ir = IRFunction(code.co_name, code.co_qualname, params, {s.slot_id: s for s in params},
                    {0: entry}, 0, TypeKind.OBJECT, can_release_gil=False)
    receiver = ir.new_reg(TypeKind.OBJECT)
    key = ir.new_reg(TypeKind.OBJECT)
    entry.insts.extend((IRInst("load_slot", receiver, TypeKind.OBJECT, (0,)),
                        IRInst("load_slot", key, TypeKind.OBJECT, (1,))))
    tail = entry
    if cache is not None:
        field, sentinel = cache
        container = ir.new_reg(TypeKind.OBJECT)
        value = ir.new_reg(TypeKind.OBJECT)
        found = ir.new_reg(TypeKind.BOOL)
        entry.insts.extend((IRInst("guarded_field", container, TypeKind.OBJECT, (receiver, field)),
                            IRInst("guarded_dict_get", value, TypeKind.OBJECT, (container, key, sentinel)),
                            IRInst("dict_get_hit", found, TypeKind.BOOL, (value, sentinel))))
        entry.term = IRTerminator("branch", (1, 2), cond_reg=found)
        ir.blocks[1] = IRBlock(1, term=IRTerminator("return", ret_reg=value, ret_ty=TypeKind.OBJECT))
        tail = ir.blocks[2] = IRBlock(2)
        ir.watched_globals.add(sentinel)
        ir.uses_builtins = True
    if direct is None:
        tail.term = IRTerminator("deopt")
    else:
        field, tests = direct
        container = ir.new_reg(TypeKind.OBJECT)
        value = ir.new_reg(TypeKind.OBJECT)
        tail.insts.extend((IRInst("guarded_field", container, TypeKind.OBJECT, (receiver, field)),
                           IRInst("guarded_subscript", value, TypeKind.OBJECT, (container, key))))
        for name in tests:
            tail.insts.append(IRInst("guard_not_instance", args=(value, name)))
            ir.watched_globals.update(("isinstance", name))
            ir.uses_builtins = True
        tail.term = IRTerminator("return", ret_reg=value, ret_ty=TypeKind.OBJECT)
    return ir


def lift_code_to_ir(
    code: types.CodeType,
    arg_types: tuple[TypeKind, ...],
    f_globals: dict[str, Any] | None = None,
    f_builtins: dict[str, Any] | None = None,
    funcobj: Any = None,
    *,
    region: list[NormInst] | None = None,
) -> IRFunction:
    if code.co_flags & (0x20 | 0x80 | 0x100 | 0x200 | 0x04 | 0x08):
        raise LiftError("generators, coroutines, *args, and **kwargs are not supported")
    raw_insts = normalize_bytecode(code) if region is None else region
    if code.co_kwonlyargcount or (
        code.co_exceptiontable and not any(ins.opname == "LIST_APPEND" for ins in raw_insts)
    ):
        raise LiftError("keyword-only arguments and exception handlers require CPython")
    if code.co_cellvars:
        raise LiftError("nested closure creation (co_cellvars) is not supported in Tier 3 yet")
    if len(arg_types) != code.co_argcount:
        raise LiftError(f"argcount mismatch: expected {code.co_argcount}, got {len(arg_types)}")
    for i, t in enumerate(arg_types):
        if t == TypeKind.UNKNOWN:
            raise LiftError(f"unsupported or unstable argument type at index {i}")

    f_globals = f_globals or {}
    f_builtins = builtins.__dict__ if f_builtins is None else f_builtins

    if not raw_insts:
        raise LiftError("empty bytecode")

    # Resolve read-only closure freevars if present (guarded by closure cell pointer checks in eval_hook)
    closure_values: dict[str, Any] = {}
    if code.co_freevars:
        if any(ins.opname in ("STORE_DEREF", "DELETE_DEREF") for ins in raw_insts):
            raise LiftError("mutable closure cells (STORE_DEREF) are not supported")
        closure = getattr(funcobj, "__closure__", None)
        if not closure or len(closure) != len(code.co_freevars) or len(closure) > 8:
            raise LiftError("closures / freevars require live function object with <=8 cells")
        for fname, cell in zip(code.co_freevars, closure):
            try:
                closure_values[fname] = cell.cell_contents
            except ValueError:
                raise LiftError(f"empty closure cell '{fname}'", stable=False)
    off_to_bid, idx_to_bid, raw_blocks, block_end_idx = _find_reachable_blocks(raw_insts)

    ir = IRFunction(
        name=code.co_name,
        qualname=getattr(code, "co_qualname", code.co_name),
        params=[],
        slots={},
        blocks={bid: IRBlock(id=bid) for bid in range(len(raw_blocks))},
        entry_block=0,
        return_type=TypeKind.UNKNOWN,
    )

    for i in range(code.co_argcount):
        pname = code.co_varnames[i]
        slot = IRSlot(slot_id=i, name=pname, ty=arg_types[i], is_param=True)
        ir.params.append(slot)
        ir.slots[i] = slot

    next_synth_slot_base = max(code.co_nlocals, len(code.co_varnames)) + 1
    if TypeKind.LIST_RECORDS in arg_types or TypeKind.TUPLE_RECORDS in arg_types:
        if (len(arg_types) != 1 or code.co_freevars or len(code.co_code) > 512
                or sum(i.opname == "FOR_ITER" for i in raw_insts) != 1):
            raise LiftError("expected a single dictionary stream")
        # Project literal reads only. Every other subscript must independently
        # resolve against this same set, or lifting the complete region fails.
        ir.record_keys = tuple(dict.fromkeys(
            a.argval for a, b in zip(raw_insts, raw_insts[1:])
            if a.opname == "LOAD_CONST" and type(a.argval) is str and b.opname == "BINARY_SUBSCR"
        ))
        if not 1 <= len(ir.record_keys) <= 8:
            raise LiftError("no bounded static field projection")
    elif "iter_unpack" in code.co_names:
        ir.record_layout = _record_layout(code, closure_values)
        if ir.record_layout[3] >= 0:
            data_slot = IRSlot(next_synth_slot_base, "_buffer", TypeKind.BYTES, is_param=True)
            ir.params.append(data_slot)
            ir.slots[next_synth_slot_base] = data_slot
            next_synth_slot_base += 1
    inferred_return_type: TypeKind = TypeKind.UNKNOWN
    merge_slot_specs: dict[tuple[int, int], TypeKind] = {}

    # Multi-pass lifting handles local slot type promotion (i64 -> f64), stack merge slots,
    # and recursive return type inference.
    for _attempt in range(4):
        next_synth_slot = next_synth_slot_base
        next_iter_id = 0
        # Keep only parameter slots and previously promoted named local slots across retries
        ir.slots = {
            sid: slot
            for sid, slot in ir.slots.items()
            if slot.is_param or sid < next_synth_slot_base
        }
        for blk in ir.blocks.values():
            blk.insts.clear()
            blk.term = None
        ir.reg_types.clear()
        ir.next_reg = 0
        ir.watched_globals.clear()
        ir.dependencies.clear()
        ir.lift_assumptions.clear()
        ir.inlined_calls = 0
        ir.virtual_objects.clear()
        projected_slots = {}
        if ir.record_keys:
            ir.virtual_objects.add("projected_record")
            record_format = ("<" if sys.byteorder == "little" else ">") + "i" * len(ir.record_keys)
        if ir.record_layout:
            ir.virtual_objects.add("binary_record")
            record_format = ir.record_layout[1]
        ir.uses_builtins = False
        ir.has_loop = False
        ir.is_recursive = False
        ir.return_type = TypeKind.UNKNOWN
        ir.return_tuple_types = ()
        need_retry = False
        bound_list_methods: dict[int, _BoundListMethodRef] = {}
        # alias_list is lowered as an ownership *move* (VM and Zig codegen), so each
        # synthetic fresh list may be bound to exactly one named local.
        moved_fresh_lists: set[int] = set()

        def alloc_slot(name: str, ty: TypeKind, *, is_fresh_list: bool = False) -> int:
            nonlocal next_synth_slot
            sid = next_synth_slot
            next_synth_slot += 1
            ir.slots[sid] = IRSlot(slot_id=sid, name=name, ty=ty, is_fresh_list=is_fresh_list)
            return sid

        merge_slot_ids: dict[tuple[int, int], int] = {
            key: alloc_slot(f"_m_{key[0]}_{key[1]}", ty)
            for key, ty in sorted(merge_slot_specs.items())
        }

        def ensure_local_slot(idx: int, ty: TypeKind, *, is_fresh_list: bool = False, is_char: bool = False) -> IRSlot:
            nonlocal need_retry
            if idx in ir.slots:
                existing = ir.slots[idx]
                if existing.is_char != is_char:
                    raise LiftError(f"unstable character representation for local '{existing.name}'")
                if existing.ty == ty:
                    return existing
                if existing.ty == TypeKind.UNKNOWN and ty != TypeKind.UNKNOWN:
                    existing.ty = ty
                    need_retry = True
                    return existing
                if existing.ty == TypeKind.I64 and ty == TypeKind.F64:
                    existing.ty = TypeKind.F64
                    need_retry = True
                    return existing
                if existing.ty == TypeKind.F64 and ty == TypeKind.I64:
                    return existing
                raise LiftError(
                    f"unstable local variable type for '{existing.name}': {existing.ty.value} vs {ty.value}"
                )
            lname = code.co_varnames[idx] if idx < len(code.co_varnames) else f"_v{idx}"
            slot = IRSlot(slot_id=idx, name=lname, ty=ty, is_fresh_list=is_fresh_list, is_char=is_char)
            ir.slots[idx] = slot
            return slot

        entry_stacks: dict[int, list[Any]] = {0: []}
        lifted_blocks: set[int] = set()
        worklist: list[int] = [0]

        def emit_cast_if_needed(blk: IRBlock, val: _Reg, target_ty: TypeKind) -> _Reg:
            if val.ty == target_ty:
                return val
            if val.ty == TypeKind.I64 and target_ty == TypeKind.F64:
                r = ir.new_reg(TypeKind.F64)
                blk.insts.append(IRInst("cast_i64_to_f64", dst=r, ty=TypeKind.F64, args=(val.reg,)))
                return _Reg(r, TypeKind.F64)
            raise LiftError(f"cannot implicitly cast {val.ty.value} to {target_ty.value}")

        def emit_sequence_length(blk: IRBlock, val: Any) -> int | None:
            if _product(val) and val.kind != "projected_record":
                ir.virtual_objects.add(val.kind)
                r = ir.new_reg(TypeKind.I64)
                blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(len(val.items),)))
                return r
            if isinstance(val, _Reg) and val.ty.is_sequence:
                r = ir.new_reg(TypeKind.I64)
                blk.insts.append(IRInst("seq_len", dst=r, ty=TypeKind.I64, args=(val.reg,), attrs={"src_ty": val.ty}))
                return r
            if isinstance(val, _FreshListRef):
                r = ir.new_reg(TypeKind.I64)
                blk.insts.append(IRInst("fresh_list_len", dst=r, ty=TypeKind.I64, args=(val.slot_id,)))
                return r
            return None

        def emit_truthy(blk: IRBlock, val: Any) -> int:
            length = emit_sequence_length(blk, val)
            if length is not None:
                val = _Reg(length, TypeKind.I64)
            if not isinstance(val, _Reg):
                raise LiftError(f"cannot evaluate truthiness of {val!r}")
            if val.ty == TypeKind.BOOL:
                return val.reg
            if val.is_char:
                # ASCII characters retain Python's one-character string truth,
                # including the character whose unboxed byte value is zero.
                r = ir.new_reg(TypeKind.BOOL)
                blk.insts.append(IRInst("const_bool", dst=r, ty=TypeKind.BOOL, args=(True,)))
                return r
            if val.ty == TypeKind.I64:
                if ir.virtual_objects:
                    bounds = _integer_bounds(blk, val)
                    if bounds and 0 <= bounds[0] <= bounds[1] <= 1:
                        return val.reg
                r = ir.new_reg(TypeKind.BOOL)
                blk.insts.append(IRInst("i64_to_bool", dst=r, ty=TypeKind.BOOL, args=(val.reg,)))
                return r
            if val.ty == TypeKind.F64:
                r = ir.new_reg(TypeKind.BOOL)
                blk.insts.append(IRInst("f64_to_bool", dst=r, ty=TypeKind.BOOL, args=(val.reg,)))
                return r
            raise LiftError(f"truthiness not supported for type {val.ty.value}")

        def push_edge(src_blk: IRBlock, tgt_bid: int, stack_state: list[Any]) -> None:
            nonlocal need_retry
            normalized = list(stack_state)
            # A branch joining directly at bool(x and y) only needs the
            # truth value, so the two incoming operand types need not match.
            target = raw_blocks[tgt_bid][0]
            if (target.opname == "CALL" and target.arg == 1 and len(normalized) >= 3
                    and isinstance(normalized[-2], _BuiltinRef) and normalized[-2].name == "bool"
                    and isinstance(normalized[-3], _Null)):
                normalized[-1] = _Reg(emit_truthy(src_blk, normalized[-1]), TypeKind.BOOL)
            for si, item in enumerate(normalized):
                key = (tgt_bid, si)
                if key in merge_slot_ids:
                    if not isinstance(item, _Reg):
                        raise LiftError(f"inconsistent stack merge value at bb{tgt_bid}[{si}]")
                    sid = merge_slot_ids[key]
                    slot = ir.slots[sid]
                    if item.ty != slot.ty:
                        pm = promote_numeric(slot.ty, item.ty)
                        if pm is None:
                            raise LiftError(f"incompatible stack merge types at bb{tgt_bid}[{si}]")
                        if pm != slot.ty:
                            merge_slot_specs[key] = pm
                            need_retry = True
                            continue
                        item = emit_cast_if_needed(src_blk, item, slot.ty)
                    src_blk.insts.append(IRInst("store_slot", args=(sid, item.reg)))
                    normalized[si] = _MergeSlotRef(sid, slot.ty, item.is_char)

            if tgt_bid not in entry_stacks:
                entry_stacks[tgt_bid] = normalized
                worklist.append(tgt_bid)
            else:
                prev_stack = entry_stacks[tgt_bid]
                if len(prev_stack) != len(normalized):
                    raise LiftError(
                        f"inconsistent stack depth at bb{tgt_bid}: {len(prev_stack)} vs {len(normalized)}"
                    )
                for si, (prev, cur) in enumerate(zip(prev_stack, normalized)):
                    if prev == cur:
                        continue
                    if isinstance(prev, _Reg) and isinstance(cur, _Reg) and prev.is_char == cur.is_char:
                        pm = prev.ty if prev.ty == cur.ty else promote_numeric(prev.ty, cur.ty)
                        if pm is None:
                            raise LiftError(f"incompatible stack merge types at bb{tgt_bid}[{si}]")
                        merge_slot_specs[(tgt_bid, si)] = pm
                        need_retry = True
                    elif isinstance(prev, _MergeSlotRef) and isinstance(cur, _MergeSlotRef) and prev.slot_id == cur.slot_id:
                        continue
                    else:
                        raise LiftError(f"inconsistent stack values at bb{tgt_bid}[{si}]: {prev!r} vs {cur!r}")

        def lift_block(recurse, bid: int, body=None, arguments=()):
            # Helpers execute the same abstract interpreter with an isolated
            # stack and local bindings, writing into the caller's basic block.
            nonlocal next_iter_id, need_retry, inferred_return_type
            inline = body is not None
            bindings = dict(enumerate(arguments))
            if not inline:
                if bid in lifted_blocks:
                    return
                lifted_blocks.add(bid)
            blk = ir.blocks[bid]
            stack = [] if inline else list(entry_stacks[bid])
            for si, item in enumerate(stack):
                if isinstance(item, _MergeSlotRef):
                    r = ir.new_reg(item.ty)
                    blk.insts.append(IRInst("load_slot", dst=r, ty=item.ty, args=(item.slot_id,)))
                    stack[si] = _Reg(r, item.ty, is_char=item.is_char)
            chunk = body if inline else raw_blocks[bid]

            # Cold error-raising block (e.g. `if x < 0: raise ValueError(...)`):
            # Since Tier 3 functions have zero externally-observable side effects before return,
            # cleanly deopt to CPython so the exact exception class, message, and traceback are raised!
            if chunk and chunk[-1].opname in ("RAISE_VARARGS", "RERAISE"):
                blk.term = IRTerminator("deopt")
                return

            for ins in chunk:
                op = ins.opname

                if op in ("RESUME", "NOP", "CACHE", "PRECALL", "COPY_FREE_VARS"):
                    continue

                if op == "LOAD_DEREF":
                    cname = str(ins.argval)
                    if cname not in closure_values:
                        raise LiftError(f"unknown closure cell '{cname}'", stable=False)
                    cval = closure_values[cname]
                    cell_obj = funcobj.__closure__[code.co_freevars.index(cname)]
                    ir.lift_assumptions.append(("cell", cell_obj, None, cval))
                    if ir.record_layout and type(cval) is Struct:
                        stack.append(_RecordSource())
                    elif ir.record_layout and type(cval) is bytes:
                        r = ir.new_reg(TypeKind.BYTES)
                        blk.insts.append(IRInst("load_slot", dst=r, ty=TypeKind.BYTES, args=(data_slot.slot_id,)))
                        stack.append(_Reg(r, TypeKind.BYTES))
                    elif cval is funcobj and type(cval) is types.FunctionType:
                        stack.append(_SelfFnRef())
                    elif type(cval) is types.FunctionType:
                        ir.dependencies.append((cell_obj, None, cval))
                        stack.append(cval)
                    elif cval is math:
                        stack.append(_ModuleRef(cname, math))
                    elif isinstance(cval, types.BuiltinFunctionType) and cval.__module__ == "math" and cval.__name__ in _SUPPORTED_MATH_FUNCS:
                        stack.append(_MathFnRef(cval.__name__))
                    elif isinstance(cval, types.BuiltinFunctionType) and cval.__name__ in _SUPPORTED_BUILTINS:
                        ir.uses_builtins = True
                        stack.append(_BuiltinRef(cval.__name__))
                    elif type(cval) is int and -(1 << 63) <= cval <= (1 << 63) - 1:
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(cval,)))
                        stack.append(_Reg(r, TypeKind.I64))
                    elif type(cval) is float:
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("const_f64", dst=r, ty=TypeKind.F64, args=(cval,)))
                        stack.append(_Reg(r, TypeKind.F64))
                    elif type(cval) is bool:
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst("const_bool", dst=r, ty=TypeKind.BOOL, args=(cval,)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    else:
                        raise LiftError(f"unsupported closure value '{cname}' of type {type(cval).__name__}", stable=False)
                    continue

                if op == "END_FOR":
                    for _ in range(END_FOR_POPS):
                        if not stack:
                            raise LiftError("stack underflow on END_FOR")
                        stack.pop()
                    continue

                if op == "POP_ITER":
                    for _ in range(POP_ITER_POPS):
                        if not stack:
                            raise LiftError("stack underflow on POP_ITER")
                        stack.pop()
                    continue

                if op == "TO_BOOL":
                    if not stack:
                        raise LiftError("stack underflow on TO_BOOL")
                    val = stack.pop()
                    breg = emit_truthy(blk, val)
                    stack.append(_Reg(breg, TypeKind.BOOL))
                    continue

                if op == "PUSH_NULL":
                    stack.append(_Null())
                    continue

                if op == "POP_TOP":
                    if not stack:
                        raise LiftError("stack underflow on POP_TOP")
                    stack.pop()
                    continue

                if op == "COPY":
                    k = int(ins.arg)
                    if k <= 0 or k > len(stack):
                        raise LiftError("invalid COPY index")
                    stack.append(stack[-k])
                    continue

                if op == "SWAP":
                    k = int(ins.arg)
                    if k <= 1 or k > len(stack):
                        raise LiftError("invalid SWAP index")
                    stack[-1], stack[-k] = stack[-k], stack[-1]
                    continue

                if op == "LOAD_CONST":
                    val = ins.argval
                    tp = type(val)
                    if tp is bool:
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst("const_bool", dst=r, ty=TypeKind.BOOL, args=(val,)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    elif tp is int:
                        if -(1 << 63) <= val <= (1 << 63) - 1:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(val,)))
                            stack.append(_Reg(r, TypeKind.I64))
                        else:
                            raise LiftError("constant integer outside i64 range")
                    elif tp is float:
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("const_f64", dst=r, ty=TypeKind.F64, args=(val,)))
                        stack.append(_Reg(r, TypeKind.F64))
                    elif val is None:
                        r = ir.new_reg(TypeKind.NONE)
                        blk.insts.append(IRInst("const_none", dst=r, ty=TypeKind.NONE, args=()))
                        stack.append(_Reg(r, TypeKind.NONE))
                    elif tp is str and len(val) == 1 and val.isascii():
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(ord(val),)))
                        stack.append(_Reg(r, TypeKind.I64, is_char=True))
                    elif tp is str or (tp is tuple and 0 < len(val) <= 8 and all(type(k) is str for k in val)):
                        stack.append(_Keys(val))
                    elif tp is tuple and 0 < len(val) <= 8:
                        items = []
                        ok = True
                        for el in val:
                            etp = type(el)
                            if etp is bool:
                                er = ir.new_reg(TypeKind.BOOL)
                                blk.insts.append(IRInst("const_bool", dst=er, ty=TypeKind.BOOL, args=(el,)))
                                items.append(_Reg(er, TypeKind.BOOL))
                            elif etp is int and -(1 << 63) <= el <= (1 << 63) - 1:
                                er = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("const_i64", dst=er, ty=TypeKind.I64, args=(el,)))
                                items.append(_Reg(er, TypeKind.I64))
                            elif etp is float:
                                er = ir.new_reg(TypeKind.F64)
                                blk.insts.append(IRInst("const_f64", dst=er, ty=TypeKind.F64, args=(el,)))
                                items.append(_Reg(er, TypeKind.F64))
                            elif el is None:
                                er = ir.new_reg(TypeKind.NONE)
                                blk.insts.append(IRInst("const_none", dst=er, ty=TypeKind.NONE, args=()))
                                items.append(_Reg(er, TypeKind.NONE))
                            else:
                                ok = False
                                break
                        if not ok:
                            raise LiftError("unsupported constant tuple element")
                        stack.append(_TupleVal(tuple(items)))
                    elif tp is slice:
                        if val.start is None and val.stop is None and val.step is None:
                            r_none = ir.new_reg(TypeKind.NONE)
                            blk.insts.append(IRInst("const_none", dst=r_none, ty=TypeKind.NONE, args=()))
                            nv = _Reg(r_none, TypeKind.NONE)
                            stack.append(_SliceVal(nv, nv, None))
                        else:
                            raise LiftError(f"unsupported constant slice {val!r}")
                    else:
                        raise LiftError(f"unsupported constant type {tp.__name__}")
                    continue

                if op in ("LOAD_FAST", "LOAD_FAST_CHECK"):
                    sid = int(ins.arg)
                    if sid in bindings:
                        stack.append(bindings[sid])
                        continue
                    if inline:
                        raise LiftError("helper reads an uninitialized local")
                    if sid in projected_slots:
                        fields = []
                        for field_slot in projected_slots[sid]:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("load_slot", dst=r, ty=TypeKind.I64, args=(field_slot,)))
                            fields.append(_Reg(r, TypeKind.I64))
                        stack.append(_TupleVal(tuple(fields), "projected_record", ir.record_keys))
                        continue
                    if sid in bound_list_methods:
                        stack.append(bound_list_methods[sid])
                        continue
                    if sid not in ir.slots:
                        raise LiftError(f"load of uninitialized local slot {sid}")
                    slot = ir.slots[sid]
                    if slot.is_fresh_list:
                        stack.append(_FreshListRef(sid))
                    else:
                        r = ir.new_reg(slot.ty)
                        blk.insts.append(IRInst("load_slot", dst=r, ty=slot.ty, args=(sid,)))
                        stack.append(_Reg(r, slot.ty, is_char=slot.is_char, param_idx=sid if slot.is_param else None))
                    continue

                if op == "LOAD_FAST_AND_CLEAR":
                    stack.append(_SavedLocal())
                    continue

                if op == "STORE_FAST":
                    sid = int(ins.arg)
                    if not stack:
                        raise LiftError("stack underflow on STORE_FAST")
                    val = stack.pop()
                    if not inline and sid in projected_slots:
                        raise LiftError("projected row rebinding")
                    if not inline and _product(val) and val.kind == "projected_record":
                        # A row may be read in a conditional block. Reuse the
                        # normal slot initialization proof for every field.
                        if (sid in ir.slots or any(i.opname == "STORE_FAST" and i.arg == sid and i is not ins
                                                 for i in raw_insts)):
                            raise LiftError("row alias has multiple definitions")
                        slots = [alloc_slot("_field", TypeKind.I64) for _ in val.items]
                        for field_slot, item in zip(slots, val.items):
                            blk.insts.append(IRInst("store_slot", args=(field_slot, item.reg)))
                        projected_slots[sid] = slots
                        continue
                    if inline or _product(val):
                        if not (_product(val) or _scalar(val)):
                            raise LiftError("unsupported helper binding")
                        if not inline:
                            # Block-local aliases only. No loop-carried object,
                            # conditional rebinding, or load on a different edge.
                            if (sid in ir.slots or sid in bound_list_methods or
                                    any(i.arg == sid and "FAST" in i.opname
                                        for other, parts in enumerate(raw_blocks) if other != bid for i in parts)):
                                raise LiftError("product escapes its defining block")
                        if _product(val):
                            ir.virtual_objects.add(val.kind)
                        bindings[sid] = val
                        continue
                    if sid in bindings:
                        raise LiftError("product local changes representation")
                    if isinstance(val, _SavedLocal):
                        continue
                    if isinstance(val, _BoundListMethodRef):
                        if ir.record_keys:
                            raise LiftError("bound method escape")
                        bound_list_methods[sid] = val
                        continue
                    bound_list_methods.pop(sid, None)
                    if isinstance(val, _FreshListRef):
                        if val.slot_id != sid:
                            if val.slot_id < next_synth_slot_base or val.slot_id in moved_fresh_lists:
                                raise LiftError("aliasing a live fresh list between locals is not supported")
                            moved_fresh_lists.add(val.slot_id)
                        ensure_local_slot(sid, ir.slots[val.slot_id].ty, is_fresh_list=True)
                        blk.insts.append(IRInst("alias_list", args=(sid, val.slot_id)))
                        ir.slots[sid].is_fresh_list = True
                        continue
                    if not isinstance(val, _Reg):
                        raise LiftError(f"cannot store non-value {val!r} into local")
                    slot = ensure_local_slot(sid, val.ty, is_char=val.is_char)
                    v2 = emit_cast_if_needed(blk, val, slot.ty)
                    blk.insts.append(IRInst("store_slot", args=(sid, v2.reg)))
                    continue

                if op == "LOAD_GLOBAL":
                    push_null = ins.push_null
                    gname = str(ins.argval)
                    loaded: Any
                    if (inline and type(f_globals.get(gname)) is not types.FunctionType
                            and not (gname == "len" and gname not in f_globals)):
                        raise LiftError("unsupported helper global")
                    if gname in f_globals:
                        ir.watched_globals.add(gname)
                        gval = f_globals[gname]
                        ir.lift_assumptions.append(("dict_val", f_globals, gname, gval))
                        if gval is funcobj and type(gval) is types.FunctionType:
                            loaded = _SelfFnRef()
                        elif type(gval) is types.FunctionType:
                            ir.dependencies.append((f_globals, gname, gval))
                            loaded = gval
                        elif gval is math:
                            loaded = _ModuleRef(gname, math)
                        elif isinstance(gval, types.BuiltinFunctionType) and gval.__module__ == "math" and gval.__name__ in _SUPPORTED_MATH_FUNCS:
                            loaded = _MathFnRef(gval.__name__)
                        elif isinstance(gval, types.BuiltinFunctionType) and gval.__name__ in _SUPPORTED_BUILTINS:
                            ir.uses_builtins = True
                            loaded = _BuiltinRef(gval.__name__)
                        elif type(gval) is int and -(1 << 63) <= gval <= (1 << 63) - 1:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(gval,)))
                            loaded = _Reg(r, TypeKind.I64)
                        elif type(gval) is float:
                            r = ir.new_reg(TypeKind.F64)
                            blk.insts.append(IRInst("const_f64", dst=r, ty=TypeKind.F64, args=(gval,)))
                            loaded = _Reg(r, TypeKind.F64)
                        elif type(gval) is bool:
                            r = ir.new_reg(TypeKind.BOOL)
                            blk.insts.append(IRInst("const_bool", dst=r, ty=TypeKind.BOOL, args=(gval,)))
                            loaded = _Reg(r, TypeKind.BOOL)
                        else:
                            raise LiftError(f"unsupported global '{gname}' of type {type(gval).__name__}", stable=False)
                    elif gname in f_builtins and gname in _SUPPORTED_BUILTINS:
                        ir.watched_globals.add(gname)
                        ir.uses_builtins = True
                        bval = f_builtins[gname]
                        expected = BUILTIN_RANGE if gname == "range" else getattr(builtins, gname, None)
                        if bval is not None and bval is expected:
                            ir.lift_assumptions.append(("dict_absent", f_globals, gname, None))
                            ir.lift_assumptions.append(("dict_val", f_builtins, gname, bval))
                            loaded = _BuiltinRef(gname)
                        else:
                            raise LiftError(f"builtin '{gname}' has been shadowed", stable=False)
                    else:
                        raise LiftError(f"unknown or unsupported global '{gname}'", stable=False)
                    if push_null:
                        if CALL_NULL_BEFORE_CALLABLE:
                            stack.append(_Null())
                            stack.append(loaded)
                        else:
                            stack.append(loaded)
                            stack.append(_Null())
                    else:
                        stack.append(loaded)
                    continue

                if op == "LOAD_ATTR":
                    push_self_or_null = ins.push_null
                    attr_name = str(ins.argval)
                    obj = stack.pop()
                    if (isinstance(obj, _RecordSource) and obj.data is None and attr_name == "iter_unpack"
                            and push_self_or_null and CALL_NULL_BEFORE_CALLABLE):
                        stack.extend((_Null(), _BuiltinRef("iter_unpack")))
                        continue
                    if isinstance(obj, _ModuleRef) and obj.mod is math and attr_name in _SUPPORTED_MATH_FUNCS:
                        current = getattr(math, attr_name, None)
                        if (type(current) is not types.BuiltinFunctionType
                                or current.__module__ != "math" or current.__name__ != attr_name):
                            raise LiftError("math function has been replaced", stable=False)
                        ir.dependencies.append((vars(math), attr_name, current))
                        ir.lift_assumptions.append(("dict_val", vars(math), attr_name, current))
                        ref = _MathFnRef(attr_name)
                        if push_self_or_null:
                            if CALL_NULL_BEFORE_CALLABLE:
                                stack.append(_Null())
                                stack.append(ref)
                            else:
                                stack.append(ref)
                                stack.append(_Null())
                        else:
                            stack.append(ref)
                        continue
                    if isinstance(obj, _ModuleRef) and obj.mod is math and attr_name in ("pi", "e", "tau"):
                        value = getattr(math, attr_name, None)
                        if type(value) is not float:
                            raise LiftError("math constant has changed type", stable=False)
                        ir.dependencies.append((vars(math), attr_name, value))
                        ir.lift_assumptions.append(("dict_val", vars(math), attr_name, value))
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("const_f64", dst=r, ty=TypeKind.F64, args=(value,)))
                        stack.append(_Reg(r, TypeKind.F64))
                        continue
                    if isinstance(obj, _FreshListRef) and attr_name in ("append", "pop", "insert"):
                        ref = _BoundListMethodRef(obj.slot_id, attr_name)
                        if push_self_or_null:
                            if CALL_NULL_BEFORE_CALLABLE:
                                stack.append(_Null())
                                stack.append(ref)
                            else:
                                stack.append(ref)
                                stack.append(_Null())
                        else:
                            stack.append(ref)
                        continue
                    raise LiftError(f"unsupported attribute access '.{attr_name}' on {obj!r}")

                if op == "BUILD_CONST_KEY_MAP" or (op == "BUILD_LIST" and ins.arg >= 2):
                    count = int(ins.arg)
                    kind = "record" if op == "BUILD_CONST_KEY_MAP" else "list"
                    keys = ()
                    if kind == "record":
                        names = stack.pop()
                        if (not isinstance(names, _Keys) or type(names.value) is not tuple
                                or len(names.value) != count or len(set(names.value)) != count):
                            raise LiftError("expected distinct static record fields")
                        keys = names.value
                    product = _TupleVal(tuple(stack[-count:]), kind, keys)
                    if not 1 <= count <= 8 or not _product(product):
                        raise LiftError("expected a small numeric product")
                    del stack[-count:]
                    ir.virtual_objects.add(kind)
                    stack.append(product)
                    continue

                if op == "BUILD_LIST":
                    count = int(ins.arg)
                    if count == 0:
                        lsid = alloc_slot(f"_list_{next_synth_slot}", TypeKind.UNKNOWN, is_fresh_list=True)
                        blk.insts.append(IRInst("list_new", args=(lsid,)))
                        stack.append(_FreshListRef(lsid))
                        continue
                    if count == 1:
                        elem = stack.pop()
                        if isinstance(elem, _Reg) and elem.ty in (TypeKind.I64, TypeKind.F64):
                            stack.append(_SingletonListVal(elem))
                            continue
                    raise LiftError("only empty BUILD_LIST or [val] * n repeat is supported")

                if op == "LIST_APPEND":
                    depth = int(ins.arg)
                    val = stack.pop()
                    if not isinstance(val, _Reg):
                        raise LiftError("LIST_APPEND requires typed scalar value")
                    target_list = stack[-depth]
                    if not isinstance(target_list, _FreshListRef):
                        raise LiftError("LIST_APPEND target is not a fresh list")
                    lslot = ir.slots[target_list.slot_id]
                    if val.ty == TypeKind.I64:
                        want = TypeKind.LIST_I64
                    elif val.ty == TypeKind.F64:
                        want = TypeKind.LIST_F64
                    else:
                        raise LiftError(f"LIST_APPEND unsupported element type {val.ty.value}")
                    if lslot.ty == TypeKind.UNKNOWN:
                        lslot.ty = want
                    elif lslot.ty == TypeKind.LIST_I64 and want == TypeKind.LIST_F64:
                        lslot.ty = TypeKind.LIST_F64
                        need_retry = True
                    elif lslot.ty != want:
                        val = emit_cast_if_needed(blk, val, TypeKind.F64)
                    blk.insts.append(IRInst("list_append", args=(target_list.slot_id, val.reg)))
                    continue

                if op == "BUILD_TUPLE":
                    count = int(ins.arg)
                    items = tuple(stack[-count:]) if count > 0 else ()
                    if count > 0:
                        del stack[-count:]
                    stack.append(_TupleVal(items))
                    continue

                if op == "UNPACK_SEQUENCE":
                    count = int(ins.arg)
                    val = stack.pop()
                    if isinstance(val, _TupleVal) and val.kind in ("tuple", "list") and len(val.items) == count:
                        for item in reversed(val.items):
                            stack.append(item)
                        continue
                    if count == 2 and isinstance(val, _Reg) and val.ty.tup2_seq_type is not None and val.param_idx is not None:
                        seq_ty = val.ty.tup2_seq_type
                        r0 = ir.new_reg(TypeKind.I64)
                        r1 = ir.new_reg(seq_ty)
                        blk.insts.append(
                            IRInst("unpack_tup2", dst=r0, ty=TypeKind.I64, args=(val.param_idx,), attrs={"r1": r1, "ty1": seq_ty})
                        )
                        # Push in reverse order so first STORE_FAST pops r0 and second pops r1
                        stack.append(_Reg(r1, seq_ty))
                        stack.append(_Reg(r0, TypeKind.I64))
                        continue
                    raise LiftError("UNPACK_SEQUENCE only supported on static tuples / zip / enumerate")

                if op == "BINARY_OP":
                    rhs = stack.pop()
                    lhs = stack.pop()
                    op_sym = ins.argrepr
                    # Support `[val] * n` and `n * [val]` fresh list allocation!
                    if op_sym == "*" and isinstance(lhs, _SingletonListVal) and isinstance(rhs, _Reg) and rhs.ty == TypeKind.I64:
                        lty = TypeKind.LIST_I64 if lhs.elem.ty == TypeKind.I64 else TypeKind.LIST_F64
                        lsid = alloc_slot(f"_arr_{next_synth_slot}", lty, is_fresh_list=True)
                        blk.insts.append(IRInst("list_repeat", args=(lsid, lhs.elem.reg, rhs.reg), attrs={"elem_ty": lhs.elem.ty}))
                        stack.append(_FreshListRef(lsid))
                        continue
                    if op_sym == "*" and isinstance(rhs, _SingletonListVal) and isinstance(lhs, _Reg) and lhs.ty == TypeKind.I64:
                        lty = TypeKind.LIST_I64 if rhs.elem.ty == TypeKind.I64 else TypeKind.LIST_F64
                        lsid = alloc_slot(f"_arr_{next_synth_slot}", lty, is_fresh_list=True)
                        blk.insts.append(IRInst("list_repeat", args=(lsid, rhs.elem.reg, lhs.reg), attrs={"elem_ty": rhs.elem.ty}))
                        stack.append(_FreshListRef(lsid))
                        continue

                    if not (isinstance(lhs, _Reg) and isinstance(rhs, _Reg)):
                        raise LiftError("BINARY_OP on non-scalar values")
                    if lhs.is_char or rhs.is_char:
                        raise LiftError("string arithmetic not supported in Tier 3 IR")
                    ir_op = _BINOP_MAP.get(op_sym)
                    if ir_op is None:
                        raise LiftError(f"unsupported binary op '{op_sym}'")
                    if ir_op == "add" and lhs.ty == TypeKind.I64 and rhs.ty == TypeKind.BOOL:
                        # Both VM representations use a u64 cell. A canonical
                        # predicate has the proven integer interval [0, 1].
                        ir.virtual_objects.add("predicate")
                        rhs = _Reg(rhs.reg, TypeKind.I64)
                    if ir_op == "truediv":
                        if not (lhs.ty.is_numeric and rhs.ty.is_numeric):
                            raise LiftError("truediv requires numeric operands")
                        la = emit_cast_if_needed(blk, lhs, TypeKind.F64)
                        rb = emit_cast_if_needed(blk, rhs, TypeKind.F64)
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("f64_div", dst=r, ty=TypeKind.F64, args=(la.reg, rb.reg)))
                        stack.append(_Reg(r, TypeKind.F64))
                    elif ir_op in ("bitand", "bitor", "bitxor", "lshift", "rshift"):
                        if lhs.ty != TypeKind.I64 or rhs.ty != TypeKind.I64:
                            raise LiftError("bitwise op requires i64 operands")
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst(f"i64_{ir_op}", dst=r, ty=TypeKind.I64, args=(lhs.reg, rhs.reg)))
                        stack.append(_Reg(r, TypeKind.I64))
                    elif ir_op == "pow":
                        if lhs.ty == TypeKind.F64 or rhs.ty == TypeKind.F64:
                            la = emit_cast_if_needed(blk, lhs, TypeKind.F64)
                            rb = emit_cast_if_needed(blk, rhs, TypeKind.F64)
                            r = ir.new_reg(TypeKind.F64)
                            blk.insts.append(IRInst("f64_pow", dst=r, ty=TypeKind.F64, args=(la.reg, rb.reg)))
                            stack.append(_Reg(r, TypeKind.F64))
                        elif lhs.ty == TypeKind.I64 and rhs.ty == TypeKind.I64:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("i64_pow", dst=r, ty=TypeKind.I64, args=(lhs.reg, rhs.reg)))
                            stack.append(_Reg(r, TypeKind.I64))
                        else:
                            raise LiftError("pow requires numeric operands")
                    else:
                        res_ty = promote_numeric(lhs.ty, rhs.ty)
                        if res_ty is None:
                            raise LiftError(f"unsupported binary op '{op_sym}' on {lhs.ty.value}, {rhs.ty.value}")
                        la = emit_cast_if_needed(blk, lhs, res_ty)
                        rb = emit_cast_if_needed(blk, rhs, res_ty)
                        r = ir.new_reg(res_ty)
                        prefix = "i64" if res_ty == TypeKind.I64 else "f64"
                        blk.insts.append(IRInst(f"{prefix}_{ir_op}", dst=r, ty=res_ty, args=(la.reg, rb.reg)))
                        stack.append(_Reg(r, res_ty))
                    continue

                if op in ("UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT", "UNARY_NOT"):
                    val = stack.pop()
                    if not isinstance(val, _Reg):
                        raise LiftError(f"{op} on non-value")
                    if val.is_char and op != "UNARY_NOT":
                        raise LiftError("unary arithmetic on an ASCII character")
                    if op == "UNARY_NOT":
                        breg = emit_truthy(blk, val)
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst("bool_not", dst=r, ty=TypeKind.BOOL, args=(breg,)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    elif op == "UNARY_POSITIVE":
                        if not val.ty.is_numeric:
                            raise LiftError("UNARY_POSITIVE requires numeric")
                        stack.append(val)
                    elif op == "UNARY_NEGATIVE":
                        if val.ty == TypeKind.I64:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("i64_neg", dst=r, ty=TypeKind.I64, args=(val.reg,)))
                            stack.append(_Reg(r, TypeKind.I64))
                        elif val.ty == TypeKind.F64:
                            r = ir.new_reg(TypeKind.F64)
                            blk.insts.append(IRInst("f64_neg", dst=r, ty=TypeKind.F64, args=(val.reg,)))
                            stack.append(_Reg(r, TypeKind.F64))
                        else:
                            raise LiftError("UNARY_NEGATIVE requires numeric")
                    elif op == "UNARY_INVERT":
                        if val.ty != TypeKind.I64:
                            raise LiftError("UNARY_INVERT requires i64")
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("i64_invert", dst=r, ty=TypeKind.I64, args=(val.reg,)))
                        stack.append(_Reg(r, TypeKind.I64))
                    continue

                if op == "COMPARE_OP":
                    rhs = stack.pop()
                    lhs = stack.pop()
                    if not (isinstance(lhs, _Reg) and isinstance(rhs, _Reg)):
                        raise LiftError("COMPARE_OP on non-scalar values")
                    if lhs.is_char != rhs.is_char:
                        raise LiftError("cannot compare char and non-char directly")
                    cmp_sym = str(ins.argval)
                    cmp_name = _CMP_MAP.get(cmp_sym)
                    if cmp_name is None:
                        raise LiftError(f"unsupported comparison '{cmp_sym}'")
                    if lhs.ty == TypeKind.BOOL and rhs.ty == TypeKind.BOOL and cmp_name in ("eq", "ne"):
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst(f"bool_{cmp_name}", dst=r, ty=TypeKind.BOOL, args=(lhs.reg, rhs.reg)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    elif lhs.ty == TypeKind.I64 and rhs.ty == TypeKind.F64:
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst(f"i64_f64_{cmp_name}", dst=r, ty=TypeKind.BOOL, args=(lhs.reg, rhs.reg)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    elif lhs.ty == TypeKind.F64 and rhs.ty == TypeKind.I64:
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst(f"f64_i64_{cmp_name}", dst=r, ty=TypeKind.BOOL, args=(lhs.reg, rhs.reg)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    elif lhs.ty == rhs.ty and lhs.ty.is_numeric:
                        r = ir.new_reg(TypeKind.BOOL)
                        prefix = "i64" if lhs.ty == TypeKind.I64 else "f64"
                        blk.insts.append(IRInst(f"{prefix}_{cmp_name}", dst=r, ty=TypeKind.BOOL, args=(lhs.reg, rhs.reg)))
                        stack.append(_Reg(r, TypeKind.BOOL))
                    else:
                        raise LiftError(f"unsupported compare '{cmp_sym}' on {lhs.ty.value}, {rhs.ty.value}")
                    continue

                if op == "BUILD_SLICE":
                    cnt = int(ins.arg)
                    if cnt == 2:
                        stop_v = stack.pop()
                        start_v = stack.pop()
                        stack.append(_SliceVal(start_v, stop_v, None))
                        continue
                    if cnt == 3:
                        step_v = stack.pop()
                        stop_v = stack.pop()
                        start_v = stack.pop()
                        stack.append(_SliceVal(start_v, stop_v, step_v))
                        continue
                    raise LiftError(f"unsupported BUILD_SLICE {cnt}")

                if op == "BINARY_SLICE":
                    stop_v = stack.pop()
                    start_v = stack.pop()
                    seq_val = stack.pop()
                    if (
                        isinstance(seq_val, _FreshListRef)
                        and isinstance(start_v, _Reg) and start_v.ty == TypeKind.NONE
                        and isinstance(stop_v, _Reg) and stop_v.ty == TypeKind.NONE
                    ):
                        src_slot = ir.slots[seq_val.slot_id]
                        if src_slot.ty not in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                            raise LiftError("BINARY_SLICE copy on untyped fresh list")
                        dst_sid = alloc_slot(f"_copy_{next_synth_slot}", src_slot.ty, is_fresh_list=True)
                        blk.insts.append(IRInst("list_copy", args=(dst_sid, seq_val.slot_id)))
                        stack.append(_FreshListRef(dst_sid))
                        continue
                    raise LiftError("BINARY_SLICE only supported for fresh_list[:]")

                if op == "STORE_SLICE":
                    stop_v = stack.pop()
                    start_v = stack.pop()
                    container = stack.pop()
                    rhs_val = stack.pop()
                    if (
                        isinstance(container, _FreshListRef)
                        and isinstance(rhs_val, _FreshListRevPrefixVal)
                        and rhs_val.slot_id == container.slot_id
                        and isinstance(start_v, _Reg) and start_v.ty == TypeKind.NONE
                        and isinstance(stop_v, _Reg) and stop_v.ty == TypeKind.I64
                    ):
                        blk.insts.append(IRInst("list_rev_prefix", args=(container.slot_id, rhs_val.k_reg, stop_v.reg)))
                        continue
                    raise LiftError("STORE_SLICE only supported for in-place fresh_list[:k+1] = fresh_list[k::-1]")

                if op == "BINARY_SUBSCR":
                    idx_val = stack.pop()
                    seq_val = stack.pop()
                    if _product(seq_val):
                        if seq_val.kind in ("record", "projected_record"):
                            key = idx_val.value if isinstance(idx_val, _Keys) else None
                            if isinstance(idx_val, _Reg) and idx_val.is_char:
                                key = next((chr(i.args[0]) for i in blk.insts
                                            if i.dst == idx_val.reg and i.op == "const_i64"), None)
                            if key not in seq_val.keys:
                                raise LiftError("unknown record field")
                            index = seq_val.keys.index(key)
                        else:
                            bounds = _integer_bounds(blk, idx_val)
                            if (bounds is None or bounds[0] != bounds[1]
                                    or not -len(seq_val.items) <= bounds[0] < len(seq_val.items)):
                                raise LiftError("index outside proven product range")
                            index = bounds[0]
                        ir.virtual_objects.add(seq_val.kind)
                        stack.append(seq_val.items[index])
                        continue
                    if isinstance(idx_val, _SliceVal) and isinstance(seq_val, _FreshListRef):
                        is_none_start = isinstance(idx_val.start, _Reg) and idx_val.start.ty == TypeKind.NONE
                        is_none_stop = isinstance(idx_val.stop, _Reg) and idx_val.stop.ty == TypeKind.NONE
                        is_none_step = idx_val.step is None or (isinstance(idx_val.step, _Reg) and idx_val.step.ty == TypeKind.NONE)
                        if is_none_start and is_none_stop and is_none_step:
                            src_slot = ir.slots[seq_val.slot_id]
                            if src_slot.ty not in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                                raise LiftError("slice copy on untyped fresh list")
                            dst_sid = alloc_slot(f"_copy_{next_synth_slot}", src_slot.ty, is_fresh_list=True)
                            blk.insts.append(IRInst("list_copy", args=(dst_sid, seq_val.slot_id)))
                            stack.append(_FreshListRef(dst_sid))
                            continue
                        # Recognize fresh_list[k::-1] (start=k:i64, stop=None, step=const(-1))
                        if (
                            isinstance(idx_val.start, _Reg) and idx_val.start.ty == TypeKind.I64
                            and is_none_stop
                            and isinstance(idx_val.step, _Reg) and idx_val.step.ty == TypeKind.I64
                        ):
                            step_const = None
                            for pi in reversed(blk.insts):
                                if pi.dst == idx_val.step.reg:
                                    if pi.op == "const_i64":
                                        step_const = pi.args[0]
                                    break
                            if step_const == -1:
                                stack.append(_FreshListRevPrefixVal(seq_val.slot_id, idx_val.start.reg))
                                continue
                        raise LiftError("unsupported fresh list slice expression")
                    if not (isinstance(idx_val, _Reg) and idx_val.ty == TypeKind.I64):
                        raise LiftError("BINARY_SUBSCR requires i64 index")
                    if isinstance(seq_val, _FreshListRef):
                        lslot = ir.slots[seq_val.slot_id]
                        if lslot.ty == TypeKind.LIST_I64:
                            r = ir.new_reg(TypeKind.I64)
                            blk.insts.append(IRInst("fresh_list_get_i64", dst=r, ty=TypeKind.I64, args=(seq_val.slot_id, idx_val.reg)))
                            stack.append(_Reg(r, TypeKind.I64))
                            continue
                        if lslot.ty == TypeKind.LIST_F64:
                            r = ir.new_reg(TypeKind.F64)
                            blk.insts.append(IRInst("fresh_list_get_f64", dst=r, ty=TypeKind.F64, args=(seq_val.slot_id, idx_val.reg)))
                            stack.append(_Reg(r, TypeKind.F64))
                            continue
                        raise LiftError("BINARY_SUBSCR on untyped fresh list")
                    if not isinstance(seq_val, _Reg):
                        raise LiftError("BINARY_SUBSCR requires typed sequence")
                    if seq_val.ty in (TypeKind.LIST_I64, TypeKind.TUPLE_I64):
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("seq_get_i64", dst=r, ty=TypeKind.I64, args=(seq_val.reg, idx_val.reg)))
                        stack.append(_Reg(r, TypeKind.I64))
                    elif seq_val.ty in (TypeKind.LIST_F64, TypeKind.TUPLE_F64):
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("seq_get_f64", dst=r, ty=TypeKind.F64, args=(seq_val.reg, idx_val.reg)))
                        stack.append(_Reg(r, TypeKind.F64))
                    elif seq_val.ty in (TypeKind.BYTES, TypeKind.BYTEARRAY):
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("bytes_get_u8", dst=r, ty=TypeKind.I64, args=(seq_val.reg, idx_val.reg)))
                        stack.append(_Reg(r, TypeKind.I64))
                    elif seq_val.ty == TypeKind.STR:
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("bytes_get_u8", dst=r, ty=TypeKind.I64, args=(seq_val.reg, idx_val.reg)))
                        stack.append(_Reg(r, TypeKind.I64, is_char=True))
                    else:
                        raise LiftError(f"BINARY_SUBSCR unsupported sequence type {seq_val.ty.value}")
                    continue

                if op == "STORE_SUBSCR":
                    # Stack: [..., val, container, index] -> container[index] = val
                    # ONLY allowed on freshly allocated local lists (zero externally observable side effects on deopt!)
                    idx_val = stack.pop()
                    container = stack.pop()
                    val = stack.pop()
                    if not isinstance(container, _FreshListRef):
                        raise LiftError("STORE_SUBSCR only allowed on freshly allocated local lists (side-effect safety)")
                    if (
                        isinstance(idx_val, _SliceVal)
                        and isinstance(val, _FreshListRevPrefixVal)
                        and val.slot_id == container.slot_id
                        and isinstance(idx_val.start, _Reg) and idx_val.start.ty == TypeKind.NONE
                        and isinstance(idx_val.stop, _Reg) and idx_val.stop.ty == TypeKind.I64
                        and (idx_val.step is None or (isinstance(idx_val.step, _Reg) and idx_val.step.ty == TypeKind.NONE))
                    ):
                        blk.insts.append(IRInst("list_rev_prefix", args=(container.slot_id, val.k_reg, idx_val.stop.reg)))
                        continue
                    if not (isinstance(idx_val, _Reg) and idx_val.ty == TypeKind.I64 and isinstance(val, _Reg)):
                        raise LiftError("STORE_SUBSCR requires i64 index and typed scalar value")
                    lslot = ir.slots[container.slot_id]
                    if lslot.ty == TypeKind.LIST_I64 and val.ty == TypeKind.I64:
                        blk.insts.append(IRInst("fresh_list_set", args=(container.slot_id, idx_val.reg, val.reg)))
                    elif lslot.ty == TypeKind.LIST_F64 and val.ty.is_numeric:
                        v2 = emit_cast_if_needed(blk, val, TypeKind.F64)
                        blk.insts.append(IRInst("fresh_list_set", args=(container.slot_id, idx_val.reg, v2.reg)))
                    else:
                        raise LiftError(f"STORE_SUBSCR type mismatch {lslot.ty.value} vs {val.ty.value}")
                    continue

                if op == "CALL":
                    nargs = int(ins.arg)
                    call_args = stack[-nargs:] if nargs > 0 else []
                    if nargs > 0:
                        del stack[-nargs:]
                    if len(stack) < 2:
                        raise LiftError("malformed CALL stack")
                    top1 = stack.pop()
                    top2 = stack.pop()
                    callee = top1 if isinstance(top2, _Null) else top2

                    if type(callee) is types.FunctionType:
                        child = _inline_body(ir, callee, call_args, f_globals, f_builtins)
                        result = recurse(recurse, bid, child, call_args)
                        if _product(result):
                            ir.virtual_objects.add(result.kind)
                        elif not _scalar(result):
                            raise LiftError("helper result cannot stay unboxed")
                        stack.append(result)
                        continue

                    if inline and not (isinstance(callee, _BuiltinRef) and callee.name == "len"):
                        raise LiftError("unsupported helper call target")
                    if isinstance(callee, _SelfFnRef):
                        if nargs != len(ir.params):
                            raise LiftError("recursive call argcount mismatch")
                        arg_regs: list[int] = []
                        for p, ca in zip(ir.params, call_args):
                            if not isinstance(ca, _Reg):
                                raise LiftError("recursive call requires scalar args")
                            ca2 = emit_cast_if_needed(blk, ca, p.ty)
                            arg_regs.append(ca2.reg)
                        ir.is_recursive = True
                        rty = inferred_return_type if inferred_return_type != TypeKind.UNKNOWN else ir.params[0].ty
                        if rty not in (TypeKind.I64, TypeKind.F64, TypeKind.BOOL):
                            raise LiftError("recursive call requires scalar return type")
                        r = ir.new_reg(rty)
                        blk.insts.append(IRInst("self_call", dst=r, ty=rty, args=tuple(arg_regs)))
                        stack.append(_Reg(r, rty))
                        continue

                    if isinstance(callee, _BuiltinRef):
                        bname = callee.name
                        if bname not in ("ord", "bool") and any(isinstance(a, _Reg) and a.is_char for a in call_args):
                            raise LiftError("character cannot be used as a numeric argument")
                        if bname == "iter_unpack" and nargs == 1:
                            if not isinstance(call_args[0], _Reg) or call_args[0].ty != TypeKind.BYTES:
                                raise LiftError("record source requires exact bytes")
                            stack.append(_RecordSource(call_args[0]))
                        elif bname == "bool" and nargs == 1:
                            ir.virtual_objects.add("predicate")
                            stack.append(_Reg(emit_truthy(blk, call_args[0]), TypeKind.BOOL))
                        elif bname == "range":
                            if nargs == 1:
                                stop = call_args[0]
                                if not (isinstance(stop, _Reg) and stop.ty == TypeKind.I64):
                                    raise LiftError("range() requires i64 arguments")
                                r0 = ir.new_reg(TypeKind.I64)
                                r1 = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                                blk.insts.append(IRInst("const_i64", dst=r1, ty=TypeKind.I64, args=(1,)))
                                stack.append(_RangeVal(r0, stop.reg, r1))
                            elif nargs == 2:
                                st, sp = call_args
                                if not (isinstance(st, _Reg) and isinstance(sp, _Reg) and st.ty == TypeKind.I64 and sp.ty == TypeKind.I64):
                                    raise LiftError("range() requires i64 arguments")
                                r1 = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("const_i64", dst=r1, ty=TypeKind.I64, args=(1,)))
                                stack.append(_RangeVal(st.reg, sp.reg, r1))
                            elif nargs == 3:
                                st, sp, step = call_args
                                if not all(isinstance(x, _Reg) and x.ty == TypeKind.I64 for x in (st, sp, step)):
                                    raise LiftError("range() requires i64 arguments")
                                stack.append(_RangeVal(st.reg, sp.reg, step.reg))
                            else:
                                raise LiftError("range() expects 1..3 arguments")
                        elif bname == "list" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _RangeVal):
                                lsid = alloc_slot(f"_lrange_{next_synth_slot}", TypeKind.LIST_I64, is_fresh_list=True)
                                blk.insts.append(IRInst("list_range", args=(lsid, a0.start_reg, a0.stop_reg, a0.step_reg)))
                                stack.append(_FreshListRef(lsid))
                            else:
                                raise LiftError("list() only supported on range(...) in Tier 3 IR")
                        elif bname == "len" and nargs == 1:
                            a0 = call_args[0]
                            r = emit_sequence_length(blk, a0)
                            if r is None:
                                raise LiftError(f"len() unsupported arg {a0!r}")
                            stack.append(_Reg(r, TypeKind.I64))
                        elif bname == "ord" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _Reg) and a0.is_char:
                                stack.append(_Reg(a0.reg, TypeKind.I64, is_char=False))
                            else:
                                raise LiftError("ord() requires ASCII character element")
                        elif bname == "abs" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _Reg) and a0.ty == TypeKind.I64:
                                r = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("i64_abs", dst=r, ty=TypeKind.I64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.I64))
                            elif isinstance(a0, _Reg) and a0.ty == TypeKind.F64:
                                r = ir.new_reg(TypeKind.F64)
                                blk.insts.append(IRInst("f64_abs", dst=r, ty=TypeKind.F64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.F64))
                            else:
                                raise LiftError("abs() requires numeric argument")
                        elif bname in ("min", "max") and nargs >= 2:
                            if not all(isinstance(x, _Reg) and x.ty.is_numeric for x in call_args):
                                raise LiftError(f"{bname}() requires numeric arguments")
                            cur: _Reg = call_args[0]
                            for nxt in call_args[1:]:
                                if cur.ty != nxt.ty:
                                    raise LiftError(f"{bname}() mixed int/float preserves concrete winner type in CPython")
                                r = ir.new_reg(cur.ty)
                                prefix = "i64" if cur.ty == TypeKind.I64 else "f64"
                                blk.insts.append(IRInst(f"{prefix}_{bname}", dst=r, ty=cur.ty, args=(cur.reg, nxt.reg)))
                                cur = _Reg(r, cur.ty)
                            stack.append(cur)
                        elif bname == "float" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _Reg) and a0.ty.is_numeric:
                                stack.append(emit_cast_if_needed(blk, a0, TypeKind.F64))
                            else:
                                raise LiftError("float() requires numeric argument")
                        elif bname == "int" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _Reg) and a0.ty == TypeKind.I64:
                                stack.append(a0)
                            elif isinstance(a0, _Reg) and a0.ty == TypeKind.F64:
                                r = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("f64_to_i64_trunc", dst=r, ty=TypeKind.I64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.I64))
                            else:
                                raise LiftError("int() requires numeric argument")
                        elif bname == "sum" and nargs == 1:
                            a0 = call_args[0]
                            if isinstance(a0, _FreshListRef):
                                lslot = ir.slots[a0.slot_id]
                                if lslot.ty == TypeKind.LIST_I64:
                                    r = ir.new_reg(TypeKind.I64)
                                    blk.insts.append(IRInst("fresh_list_sum_i64", dst=r, ty=TypeKind.I64, args=(a0.slot_id,)))
                                    stack.append(_Reg(r, TypeKind.I64))
                                elif lslot.ty == TypeKind.LIST_F64:
                                    raise LiftError("float builtin sum requires interpreter summation and empty-result semantics")
                                else:
                                    raise LiftError("sum() on untyped fresh list")
                            elif isinstance(a0, _Reg) and a0.ty in (TypeKind.LIST_I64, TypeKind.TUPLE_I64):
                                r = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("seq_sum_i64", dst=r, ty=TypeKind.I64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.I64))
                            elif isinstance(a0, _Reg) and a0.ty in (TypeKind.LIST_F64, TypeKind.TUPLE_F64):
                                raise LiftError("float builtin sum requires interpreter summation and empty-result semantics")
                            else:
                                raise LiftError(f"sum() unsupported argument {a0!r}")
                        elif bname == "zip" and nargs == 2:
                            a0, a1 = call_args
                            if isinstance(a0, _Reg) and isinstance(a1, _Reg) and a0.ty.is_sequence and a1.ty.is_sequence:
                                stack.append(_ZipVal(a0, a1))
                            else:
                                raise LiftError("zip() requires 2 typed sequence arguments")
                        elif bname == "enumerate" and nargs in (1, 2):
                            a0 = call_args[0]
                            if not (isinstance(a0, _Reg) and a0.ty.is_sequence):
                                raise LiftError("enumerate() requires typed sequence")
                            if nargs == 2:
                                st = call_args[1]
                                if not (isinstance(st, _Reg) and st.ty == TypeKind.I64):
                                    raise LiftError("enumerate() start must be i64")
                                start_reg = st.reg
                            else:
                                start_reg = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("const_i64", dst=start_reg, ty=TypeKind.I64, args=(0,)))
                            stack.append(_EnumVal(a0, start_reg))
                        else:
                            raise LiftError(f"unsupported builtin call {bname}({nargs} args)")
                    elif isinstance(callee, _MathFnRef):
                        mname = callee.name
                        if mname in _SUPPORTED_MATH_BINARY and nargs == 2:
                            a0, a1 = call_args
                            if not (isinstance(a0, _Reg) and isinstance(a1, _Reg)):
                                raise LiftError(f"math.{mname} requires numeric args")
                            la = emit_cast_if_needed(blk, a0, TypeKind.F64)
                            rb = emit_cast_if_needed(blk, a1, TypeKind.F64)
                            r = ir.new_reg(TypeKind.F64)
                            blk.insts.append(IRInst(f"math_{mname}", dst=r, ty=TypeKind.F64, args=(la.reg, rb.reg)))
                            stack.append(_Reg(r, TypeKind.F64))
                        elif mname in _SUPPORTED_MATH_UNARY and nargs == 1 and isinstance(call_args[0], _Reg) and call_args[0].ty.is_numeric:
                            a0 = emit_cast_if_needed(blk, call_args[0], TypeKind.F64)
                            if mname in ("floor", "ceil"):
                                r = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst(f"math_{mname}", dst=r, ty=TypeKind.I64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.I64))
                            else:
                                r = ir.new_reg(TypeKind.F64)
                                blk.insts.append(IRInst(f"math_{mname}", dst=r, ty=TypeKind.F64, args=(a0.reg,)))
                                stack.append(_Reg(r, TypeKind.F64))
                        else:
                            raise LiftError(f"unsupported math.{mname}({nargs} args)")
                    elif isinstance(callee, _BoundListMethodRef):
                        lslot = ir.slots[callee.slot_id]
                        if callee.method == "append" and nargs == 1:
                            val = call_args[0]
                            if not isinstance(val, _Reg) or val.is_char:
                                raise LiftError("list.append requires typed scalar value")
                            want = TypeKind.LIST_I64 if val.ty == TypeKind.I64 else TypeKind.LIST_F64 if val.ty == TypeKind.F64 else None
                            if want is None:
                                raise LiftError(f"list.append unsupported elem type {val.ty.value}")
                            if lslot.ty == TypeKind.UNKNOWN:
                                lslot.ty = want
                            elif lslot.ty == TypeKind.LIST_I64 and want == TypeKind.LIST_F64:
                                lslot.ty = TypeKind.LIST_F64
                                need_retry = True
                            elif lslot.ty != want:
                                val = emit_cast_if_needed(blk, val, TypeKind.F64)
                            blk.insts.append(IRInst("list_append", args=(callee.slot_id, val.reg)))
                            r_none = ir.new_reg(TypeKind.NONE)
                            blk.insts.append(IRInst("const_none", dst=r_none, ty=TypeKind.NONE, args=()))
                            stack.append(_Reg(r_none, TypeKind.NONE))
                        elif callee.method == "pop" and nargs in (0, 1):
                            if lslot.ty not in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                                raise LiftError("list.pop on untyped fresh list")
                            if nargs == 0:
                                idx_r = ir.new_reg(TypeKind.I64)
                                blk.insts.append(IRInst("const_i64", dst=idx_r, ty=TypeKind.I64, args=(-1,)))
                            else:
                                idx_arg = call_args[0]
                                if not (isinstance(idx_arg, _Reg) and idx_arg.ty == TypeKind.I64):
                                    raise LiftError("list.pop index must be i64")
                                idx_r = idx_arg.reg
                            elem_ty = TypeKind.I64 if lslot.ty == TypeKind.LIST_I64 else TypeKind.F64
                            r = ir.new_reg(elem_ty)
                            blk.insts.append(IRInst("fresh_list_pop", dst=r, ty=elem_ty, args=(callee.slot_id, idx_r)))
                            stack.append(_Reg(r, elem_ty))
                        elif callee.method == "insert" and nargs == 2:
                            idx_arg, val = call_args
                            if not (isinstance(idx_arg, _Reg) and idx_arg.ty == TypeKind.I64 and isinstance(val, _Reg)):
                                raise LiftError("list.insert requires i64 index and typed scalar value")
                            if lslot.ty == TypeKind.LIST_I64 and val.ty == TypeKind.I64:
                                blk.insts.append(IRInst("fresh_list_insert", args=(callee.slot_id, idx_arg.reg, val.reg)))
                            elif lslot.ty == TypeKind.LIST_F64 and val.ty.is_numeric:
                                v2 = emit_cast_if_needed(blk, val, TypeKind.F64)
                                blk.insts.append(IRInst("fresh_list_insert", args=(callee.slot_id, idx_arg.reg, v2.reg)))
                            else:
                                raise LiftError(f"list.insert type mismatch {lslot.ty.value} vs {val.ty.value}")
                            r_none = ir.new_reg(TypeKind.NONE)
                            blk.insts.append(IRInst("const_none", dst=r_none, ty=TypeKind.NONE, args=()))
                            stack.append(_Reg(r_none, TypeKind.NONE))
                        else:
                            raise LiftError(f"unsupported list.{callee.method}({nargs} args)")
                    else:
                        raise LiftError(f"unsupported call target {callee!r}")
                    continue

                if op == "GET_ITER":
                    src = stack.pop()
                    if isinstance(src, _IterState):
                        # CPython 3.13 inlined list comprehensions emit a redundant GET_ITER
                        # on an iterator already constructed before BUILD_LIST.
                        stack.append(src)
                        if ITER_STACK_SLOTS == 2:
                            stack.append(_IterExtra())
                        continue
                    iid = next_iter_id
                    next_iter_id += 1
                    ir.has_loop = True
                    if isinstance(src, _Reg) and src.ty in (TypeKind.LIST_RECORDS, TypeKind.TUPLE_RECORDS):
                        src = _RecordSource(src)
                    if isinstance(src, _RecordSource) and src.data is not None:
                        stride = sum(_FIELD_WIDTH[k] for k in record_format[1:])
                        idx_s = alloc_slot(f"_offset_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_limit_{iid}", TypeKind.I64)
                        step_s = alloc_slot(f"_stride_{iid}", TypeKind.I64)
                        start, stop, step = (ir.new_reg(TypeKind.I64) for _ in range(3))
                        blk.insts.extend((
                            IRInst("const_i64", dst=start, ty=TypeKind.I64, args=(0,)),
                            IRInst("record_length", dst=stop, ty=TypeKind.I64, args=(src.data.reg,),
                                   attrs={"stride": stride}),
                            IRInst("const_i64", dst=step, ty=TypeKind.I64, args=(stride,)),
                            IRInst("range_init", args=(idx_s, stop_s, step_s, start, stop, step)),
                        ))
                        stack.append(_IterState(iid, "records", idx_s, stop_s, step_s, src.data.reg, TypeKind.BYTES))
                    elif isinstance(src, _RangeVal):
                        idx_s = alloc_slot(f"_r_idx_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_r_stop_{iid}", TypeKind.I64)
                        step_s = alloc_slot(f"_r_step_{iid}", TypeKind.I64)
                        blk.insts.append(IRInst("range_init", args=(idx_s, stop_s, step_s, src.start_reg, src.stop_reg, src.step_reg)))
                        stack.append(_IterState(iid, "range", idx_s, stop_s, step_s, None, TypeKind.I64))
                    elif isinstance(src, _FreshListRef):
                        lslot = ir.slots[src.slot_id]
                        if lslot.ty not in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                            raise LiftError("cannot iterate untyped fresh list")
                        idx_s = alloc_slot(f"_fl_idx_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_fl_len_{iid}", TypeKind.I64)
                        r0 = ir.new_reg(TypeKind.I64)
                        rlen = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                        blk.insts.append(IRInst("fresh_list_len", dst=rlen, ty=TypeKind.I64, args=(src.slot_id,)))
                        blk.insts.append(IRInst("store_slot", args=(idx_s, r0)))
                        blk.insts.append(IRInst("store_slot", args=(stop_s, rlen)))
                        stack.append(_IterState(iid, "fresh_list", idx_s, stop_s, None, src.slot_id, lslot.ty))
                    elif isinstance(src, _Reg) and src.ty.is_sequence:
                        idx_s = alloc_slot(f"_s_idx_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_s_len_{iid}", TypeKind.I64)
                        r0 = ir.new_reg(TypeKind.I64)
                        rlen = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                        blk.insts.append(IRInst("seq_len", dst=rlen, ty=TypeKind.I64, args=(src.reg,), attrs={"src_ty": src.ty}))
                        blk.insts.append(IRInst("store_slot", args=(idx_s, r0)))
                        blk.insts.append(IRInst("store_slot", args=(stop_s, rlen)))
                        stack.append(_IterState(iid, "seq", idx_s, stop_s, None, src.reg, src.ty))
                    elif isinstance(src, _ZipVal):
                        idx_s = alloc_slot(f"_z_idx_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_z_len_{iid}", TypeKind.I64)
                        r0 = ir.new_reg(TypeKind.I64)
                        rl1 = ir.new_reg(TypeKind.I64)
                        rl2 = ir.new_reg(TypeKind.I64)
                        rmin = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                        blk.insts.append(IRInst("seq_len", dst=rl1, ty=TypeKind.I64, args=(src.left_src.reg,), attrs={"src_ty": src.left_src.ty}))
                        blk.insts.append(IRInst("seq_len", dst=rl2, ty=TypeKind.I64, args=(src.right_src.reg,), attrs={"src_ty": src.right_src.ty}))
                        blk.insts.append(IRInst("i64_min", dst=rmin, ty=TypeKind.I64, args=(rl1, rl2)))
                        blk.insts.append(IRInst("store_slot", args=(idx_s, r0)))
                        blk.insts.append(IRInst("store_slot", args=(stop_s, rmin)))
                        stack.append(_IterState(iid, "zip", idx_s, stop_s, None, src.left_src.reg, src.left_src.ty, src.right_src.reg, src.right_src.ty))
                    elif isinstance(src, _EnumVal):
                        idx_s = alloc_slot(f"_e_idx_{iid}", TypeKind.I64)
                        stop_s = alloc_slot(f"_e_len_{iid}", TypeKind.I64)
                        step_s = alloc_slot(f"_e_cnt_{iid}", TypeKind.I64)
                        r0 = ir.new_reg(TypeKind.I64)
                        rlen = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r0, ty=TypeKind.I64, args=(0,)))
                        blk.insts.append(IRInst("seq_len", dst=rlen, ty=TypeKind.I64, args=(src.src.reg,), attrs={"src_ty": src.src.ty}))
                        blk.insts.append(IRInst("store_slot", args=(idx_s, r0)))
                        blk.insts.append(IRInst("store_slot", args=(stop_s, rlen)))
                        blk.insts.append(IRInst("store_slot", args=(step_s, src.start_reg)))
                        stack.append(_IterState(iid, "enum", idx_s, stop_s, step_s, src.src.reg, src.src.ty))
                    else:
                        raise LiftError(f"GET_ITER unsupported iterable {src!r}")
                    if ITER_STACK_SLOTS == 2:
                        stack.append(_IterExtra())
                    continue

                if op == "FOR_ITER":
                    if len(stack) < ITER_STACK_SLOTS or not isinstance(stack[-ITER_STACK_SLOTS], _IterState):
                        raise LiftError("FOR_ITER without supported iterator")
                    it = stack[-ITER_STACK_SLOTS]
                    exit_bid = off_to_bid[ins.argval]
                    body_bid = idx_to_bid[block_end_idx[bid] + 1]

                    cond_r = ir.new_reg(TypeKind.BOOL)
                    if it.kind == "records":
                        blk.insts.append(IRInst("seq_has_next", dst=cond_r, ty=TypeKind.BOOL,
                                                args=(it.idx_slot, it.stop_slot)))
                        offset = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("range_next", dst=offset, ty=TypeKind.I64,
                                                args=(it.idx_slot, it.step_slot)))
                        fmt = record_format
                        items = []
                        displacement = 0
                        for field in fmt[1:]:
                            ty = TypeKind.F64 if field in "fd" else TypeKind.I64
                            r = ir.new_reg(ty)
                            blk.insts.append(IRInst("record_field", dst=r, ty=ty, args=(it.src_reg, offset, cond_r),
                                                    attrs={"offset": displacement, "format": field, "big": fmt[0] == ">"}))
                            items.append(_Reg(r, ty))
                            displacement += _FIELD_WIDTH[field]
                        yielded = (_TupleVal(tuple(items), "projected_record", ir.record_keys)
                                   if ir.record_keys else _TupleVal(tuple(items)))
                    elif it.kind == "range":
                        blk.insts.append(IRInst("range_has_next", dst=cond_r, ty=TypeKind.BOOL, args=(it.idx_slot, it.stop_slot, it.step_slot)))
                        val_r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("range_next", dst=val_r, ty=TypeKind.I64, args=(it.idx_slot, it.step_slot)))
                        yielded: Any = _Reg(val_r, TypeKind.I64)
                    elif it.kind == "fresh_list":
                        blk.insts.append(IRInst("seq_has_next", dst=cond_r, ty=TypeKind.BOOL, args=(it.idx_slot, it.stop_slot)))
                        ety = it.src_ty.element_type or TypeKind.I64
                        val_r = ir.new_reg(ety)
                        blk.insts.append(IRInst("fresh_list_next", dst=val_r, ty=ety, args=(it.idx_slot, it.src_reg), attrs={"cond_reg": cond_r}))
                        yielded = _Reg(val_r, ety)
                    elif it.kind == "seq":
                        blk.insts.append(IRInst("seq_has_next", dst=cond_r, ty=TypeKind.BOOL, args=(it.idx_slot, it.stop_slot)))
                        ety = it.src_ty.element_type or TypeKind.I64
                        val_r = ir.new_reg(ety)
                        blk.insts.append(IRInst("seq_next", dst=val_r, ty=ety, args=(it.idx_slot, it.src_reg), attrs={"src_ty": it.src_ty, "cond_reg": cond_r}))
                        yielded = _Reg(val_r, ety, is_char=(it.src_ty == TypeKind.STR))
                    elif it.kind == "zip":
                        blk.insts.append(IRInst("seq_has_next", dst=cond_r, ty=TypeKind.BOOL, args=(it.idx_slot, it.stop_slot)))
                        e1 = it.src_ty.element_type or TypeKind.I64
                        e2 = it.src2_ty.element_type or TypeKind.I64
                        r1 = ir.new_reg(e1)
                        r2 = ir.new_reg(e2)
                        blk.insts.append(IRInst("zip_next_0", dst=r1, ty=e1, args=(it.idx_slot, it.src_reg), attrs={"src_ty": it.src_ty, "cond_reg": cond_r}))
                        blk.insts.append(IRInst("zip_next_1", dst=r2, ty=e2, args=(it.idx_slot, it.src2_reg), attrs={"src_ty": it.src2_ty, "cond_reg": cond_r}))
                        yielded = _TupleVal((
                            _Reg(r1, e1, is_char=(it.src_ty == TypeKind.STR)),
                            _Reg(r2, e2, is_char=(it.src2_ty == TypeKind.STR)),
                        ))
                    elif it.kind == "enum":
                        blk.insts.append(IRInst("seq_has_next", dst=cond_r, ty=TypeKind.BOOL, args=(it.idx_slot, it.stop_slot)))
                        ety = it.src_ty.element_type or TypeKind.I64
                        rc = ir.new_reg(TypeKind.I64)
                        rv = ir.new_reg(ety)
                        blk.insts.append(IRInst("enum_next_cnt", dst=rc, ty=TypeKind.I64, args=(it.step_slot,), attrs={"cond_reg": cond_r}))
                        blk.insts.append(IRInst("seq_next", dst=rv, ty=ety, args=(it.idx_slot, it.src_reg), attrs={"src_ty": it.src_ty, "cond_reg": cond_r}))
                        yielded = _TupleVal((_Reg(rc, TypeKind.I64), _Reg(rv, ety, is_char=(it.src_ty == TypeKind.STR))))
                    else:
                        raise LiftError(f"unsupported iterator kind {it.kind}")

                    body_stack = list(stack)
                    body_stack.append(yielded)
                    if FOR_ITER_POPS_ON_EXIT:
                        exit_stack = list(stack[:-ITER_STACK_SLOTS])
                    else:
                        exit_stack = list(stack)
                        exit_stack.append(_DeadForVal())
                    push_edge(blk, body_bid, body_stack)
                    push_edge(blk, exit_bid, exit_stack)
                    blk.term = IRTerminator("branch", targets=(body_bid, exit_bid), cond_reg=cond_r)
                    return

                if op in ("JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
                    if op.startswith("JUMP_BACKWARD"):
                        ir.has_loop = True
                    tgt_bid = off_to_bid[ins.argval]
                    push_edge(blk, tgt_bid, stack)
                    blk.term = IRTerminator("jump", targets=(tgt_bid,))
                    return

                if op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
                    val = stack.pop()
                    cond_r = emit_truthy(blk, val)
                    tgt_bid = off_to_bid[ins.argval]
                    fall_bid = idx_to_bid[block_end_idx[bid] + 1]
                    push_edge(blk, tgt_bid, stack)
                    push_edge(blk, fall_bid, stack)
                    if op == "POP_JUMP_IF_TRUE":
                        blk.term = IRTerminator("branch", targets=(tgt_bid, fall_bid), cond_reg=cond_r)
                    else:
                        blk.term = IRTerminator("branch", targets=(fall_bid, tgt_bid), cond_reg=cond_r)
                    return

                if op == "RETURN_VALUE":
                    val = stack.pop()
                    if inline:
                        return val
                    if isinstance(val, _TupleVal):
                        if val.kind != "tuple":
                            raise LiftError("escaping local collection")
                        if not val.items or not all(isinstance(x, _Reg) and x.ty in (TypeKind.I64, TypeKind.F64, TypeKind.BOOL) for x in val.items):
                            raise LiftError("tuple return requires non-empty scalar tuple")
                        ttypes = tuple(x.ty for x in val.items)
                        if not ir.return_tuple_types:
                            ir.return_tuple_types = ttypes
                        elif len(ir.return_tuple_types) != len(ttypes):
                            raise LiftError("inconsistent return tuple length")
                        else:
                            # Promote numeric tuple elements if needed (e.g. (0.0, 0.0, v) vs (h, s, v))
                            merged: list[TypeKind] = []
                            for a, b in zip(ir.return_tuple_types, ttypes):
                                if a == b:
                                    merged.append(a)
                                else:
                                    pm = promote_numeric(a, b)
                                    if pm is None:
                                        raise LiftError("inconsistent return tuple element types")
                                    merged.append(pm)
                            if tuple(merged) != ir.return_tuple_types:
                                ir.return_tuple_types = tuple(merged)
                                need_retry = True
                        cast_regs = tuple(
                            emit_cast_if_needed(blk, x, t).reg
                            for x, t in zip(val.items, ir.return_tuple_types)
                        )
                        ir.return_type = TypeKind.TUPLE_F64 if TypeKind.F64 in ir.return_tuple_types else TypeKind.TUPLE_I64
                        blk.term = IRTerminator("return", ret_regs=cast_regs, ret_ty=ir.return_type)
                        return

                    if isinstance(val, _FreshListRef):
                        lslot = ir.slots[val.slot_id]
                        if lslot.ty not in (TypeKind.LIST_I64, TypeKind.LIST_F64):
                            raise LiftError("cannot return untyped empty list")
                        r = ir.new_reg(lslot.ty)
                        blk.insts.append(IRInst("fresh_list_materialize", dst=r, ty=lslot.ty, args=(val.slot_id,)))
                        val = _Reg(r, lslot.ty)
                    if not isinstance(val, _Reg):
                        raise LiftError(f"unsupported return value {val!r}")
                    if ir.return_type == TypeKind.UNKNOWN:
                        ir.return_type = val.ty
                        if inferred_return_type == TypeKind.UNKNOWN:
                            inferred_return_type = val.ty
                    elif ir.return_type != val.ty:
                        rt = promote_numeric(ir.return_type, val.ty)
                        if rt is None:
                            raise LiftError(f"inconsistent return types {ir.return_type.value} vs {val.ty.value}")
                        if rt != ir.return_type:
                            ir.return_type = rt
                            inferred_return_type = rt
                            need_retry = True
                        val = emit_cast_if_needed(blk, val, rt)
                    blk.term = IRTerminator("return", ret_reg=val.reg, ret_ty=val.ty)
                    return

                if op == "RETURN_CONST":
                    val = ins.argval
                    tp = type(val)
                    if tp is bool:
                        r = ir.new_reg(TypeKind.BOOL)
                        blk.insts.append(IRInst("const_bool", dst=r, ty=TypeKind.BOOL, args=(val,)))
                        rval = _Reg(r, TypeKind.BOOL)
                    elif tp is int and -(1 << 63) <= val <= (1 << 63) - 1:
                        r = ir.new_reg(TypeKind.I64)
                        blk.insts.append(IRInst("const_i64", dst=r, ty=TypeKind.I64, args=(val,)))
                        rval = _Reg(r, TypeKind.I64)
                    elif tp is float:
                        r = ir.new_reg(TypeKind.F64)
                        blk.insts.append(IRInst("const_f64", dst=r, ty=TypeKind.F64, args=(val,)))
                        rval = _Reg(r, TypeKind.F64)
                    elif val is None:
                        r = ir.new_reg(TypeKind.NONE)
                        blk.insts.append(IRInst("const_none", dst=r, ty=TypeKind.NONE, args=()))
                        rval = _Reg(r, TypeKind.NONE)
                    else:
                        raise LiftError(f"unsupported RETURN_CONST type {tp.__name__}")
                    if inline:
                        return rval
                    if ir.return_type == TypeKind.UNKNOWN:
                        ir.return_type = rval.ty
                        if inferred_return_type == TypeKind.UNKNOWN:
                            inferred_return_type = rval.ty
                    elif ir.return_type != rval.ty:
                        rt = promote_numeric(ir.return_type, rval.ty)
                        if rt is None:
                            raise LiftError(f"inconsistent return types {ir.return_type.value} vs {rval.ty.value}")
                        if rt != ir.return_type:
                            ir.return_type = rt
                            inferred_return_type = rt
                            need_retry = True
                        rval = emit_cast_if_needed(blk, rval, rt)
                    blk.term = IRTerminator("return", ret_reg=rval.reg, ret_ty=rval.ty)
                    return

                raise LiftError(f"unsupported bytecode opcode: {op}")

            if inline:
                raise LiftError("missing helper return")
            if blk.term is None:
                next_idx = block_end_idx[bid] + 1
                if next_idx in idx_to_bid:
                    fall_bid = idx_to_bid[next_idx]
                    push_edge(blk, fall_bid, stack)
                    blk.term = IRTerminator("jump", targets=(fall_bid,))
                else:
                    raise LiftError("block ended without terminator")

        while worklist:
            worklist.sort()
            b = worklist.pop(0)
            lift_block(lift_block, b)

        if not need_retry:
            break

    if ir.return_type == TypeKind.UNKNOWN:
        raise LiftError("could not infer concrete return type")

    # Verify definite initialization of every local slot along all reachable CFG paths
    # (preserves exact Python UnboundLocalError semantics when e.g. a loop executes 0 times).
    reachable: set[int] = set()
    preds: dict[int, list[int]] = {}
    stack_dfs = [ir.entry_block]
    while stack_dfs:
        bid = stack_dfs.pop()
        if bid in reachable or bid not in ir.blocks:
            continue
        reachable.add(bid)
        preds.setdefault(bid, [])
        t = ir.blocks[bid].term
        if t is not None:
            for tgt in t.targets:
                preds.setdefault(tgt, []).append(bid)
                if tgt not in reachable:
                    stack_dfs.append(tgt)

    def _slot_defs(blk: IRBlock) -> set[int]:
        out: set[int] = set()
        for inst in blk.insts:
            op = inst.op
            if op in ("store_slot", "list_new", "list_repeat", "list_range", "list_copy", "alias_list"):
                out.add(int(inst.args[0]))
            elif op == "range_init":
                out.add(int(inst.args[0]))
                out.add(int(inst.args[1]))
                out.add(int(inst.args[2]))
        return out

    all_slots = set(ir.slots.keys())
    entry_in = {p.slot_id for p in ir.params}
    blk_defs = {bid: _slot_defs(ir.blocks[bid]) for bid in reachable}
    in_def: dict[int, set[int]] = {bid: set(all_slots) for bid in reachable}
    out_def: dict[int, set[int]] = {bid: set(all_slots) for bid in reachable}
    in_def[ir.entry_block] = set(entry_in)
    out_def[ir.entry_block] = entry_in | blk_defs[ir.entry_block]

    changed = True
    while changed:
        changed = False
        for bid in reachable:
            if bid == ir.entry_block:
                continue
            rpreds = [p for p in preds.get(bid, ()) if p in reachable]
            new_in = set.intersection(*(out_def[p] for p in rpreds)) if rpreds else set()
            new_out = new_in | blk_defs[bid]
            if new_in != in_def[bid] or new_out != out_def[bid]:
                in_def[bid] = new_in
                out_def[bid] = new_out
                changed = True

    for bid in reachable:
        cur = set(in_def[bid])
        for inst in ir.blocks[bid].insts:
            op = inst.op
            if op == "load_slot":
                sid = int(inst.args[0])
                if sid not in cur:
                    raise LiftError(f"local slot {sid} may be read before assignment")
            elif op in ("store_slot", "list_new", "list_repeat", "list_range", "list_copy", "alias_list"):
                cur.add(int(inst.args[0]))
            elif op == "range_init":
                cur.add(int(inst.args[0]))
                cur.add(int(inst.args[1]))
                cur.add(int(inst.args[2]))

    if ir.virtual_objects:
        if sys.version_info[:2] != (3, 12):
            raise LiftError("guarded product regions require CPython 3.12")
        if need_retry or code.co_exceptiontable or bound_list_methods:
            raise LiftError("unproven product lifetime")
        if any(s.is_fresh_list for s in ir.slots.values()):
            from epona.tier3.optimizer import replace_append_only_list

            if not replace_append_only_list(ir):
                raise LiftError("cannot prove private append-only lifetime")
        _verify_products(ir)
    return ir
