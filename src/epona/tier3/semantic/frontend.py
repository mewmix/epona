"""Version-aware (CPython 3.11–3.15) bytecode-to-Semantic-IR frontend.

Lifts unmodified Python loops, comprehensions, generators, and multi-function
call graphs into canonical `SemanticFunction` nodes using `bytecode_frontend`
and `InterproceduralAnalyzer`. Every lifted computation carries a complete
`GuardSet` and `EffectMask`—no syntactic name guessing, no unguarded assumptions.
"""

from __future__ import annotations

import builtins as _builtins
import types
import sys
from typing import Any

from epona.tier3.bytecode_frontend import (
    CALL_NULL_BEFORE_CALLABLE,
    NormInst,
    normalize_bytecode,
)
from epona.tier3.semantic.interproc import (
    AnalysisDecline,
    InterproceduralAnalyzer,
    _GlobalRef,
    _MethodRef,
    _NULL_MARKER,
    _combine_semantics,
    _extract_call_parts,
    _INPLACE_STRIP,
)
from epona.tier3.semantic.ir import (
    ArithmeticSemantics,
    EffectMask,
    FloatOrder,
    GuardSet,
    IdentityContract,
    IntBounds,
    IterationDomain,
    IterationOrder,
    Laziness,
    SemBinOp,
    SemBitParallel,
    SemCall,
    SemCompare,
    SemConst,
    SemConvolution,
    SemDP,
    SemExpr,
    SemFieldAccess,
    SemGeometry,
    SemGroupBy,
    SemMapFilter,
    SemNestedBatch,
    SemParam,
    SemPrefixScan,
    SemRangeQueryBatch,
    SemReduction,
    SemSelect,
    SemSetOp,
    SemSubscript,
    SemUnaryOp,
    SemVar,
    SemanticBudget,
    SemanticFunction,
)
from epona.tier3.types import TypeKind, observe_value_type

_MISSING = object()
_BAD_CODE_FLAGS = 0x04 | 0x08 | 0x20 | 0x80 | 0x100 | 0x200  # varargs/kwargs/gen/coro


class _IterSpec:
    __slots__ = ("kind", "sources", "start", "stop", "step")

    def __init__(
        self,
        kind: str,
        sources: tuple[SemExpr, ...],
        start: SemExpr | None = None,
        stop: SemExpr | None = None,
        step: SemExpr | None = None,
    ) -> None:
        self.kind = kind
        self.sources = sources
        self.start = start
        self.stop = stop
        self.step = step


class _GenExprObj:
    """Represents an in-flight generator expression `(<genexpr>(iter_spec))`."""

    __slots__ = ("code", "iter_spec", "freevar_vals")

    def __init__(self, code: types.CodeType, iter_spec: _IterSpec, freevar_vals: tuple[Any, ...]) -> None:
        self.code = code
        self.iter_spec = iter_spec
        self.freevar_vals = freevar_vals


class _SliceExpr:
    __slots__ = ("start", "stop", "step")

    def __init__(self, start: SemExpr | None, stop: SemExpr | None, step: SemExpr | None = None) -> None:
        self.start = start
        self.stop = stop
        self.step = step


def _param_semantics(arg: Any) -> tuple[TypeKind, ArithmeticSemantics, IntBounds]:
    ty = observe_value_type(arg)
    if ty in (TypeKind.I64, TypeKind.LIST_I64, TypeKind.TUPLE_I64, TypeKind.RANGE):
        return ty, ArithmeticSemantics.EXACT_INT, IntBounds.i64()
    if ty in (TypeKind.F64, TypeKind.LIST_F64, TypeKind.TUPLE_F64):
        return ty, ArithmeticSemantics.IEEE_F64, IntBounds.unbounded()
    if ty == TypeKind.BOOL:
        return ty, ArithmeticSemantics.BOOL, IntBounds(0, 1)
    # Inspect first element for homogeneous containers of ints/tuples/objects
    if type(arg) in (list, tuple) and arg:
        x0 = arg[0]
        if type(x0) is int:
            return ty, ArithmeticSemantics.EXACT_INT, IntBounds.i64()
        if type(x0) is float:
            return ty, ArithmeticSemantics.IEEE_F64, IntBounds.unbounded()
    return ty, ArithmeticSemantics.UNKNOWN, IntBounds.unbounded()


def _infer_elem_semantics(source: SemExpr, sample_args: tuple[Any, ...]) -> tuple[ArithmeticSemantics, IntBounds, type | None]:
    if isinstance(source, SemParam) and 0 <= source.index < len(sample_args):
        arg = sample_args[source.index]
        if type(arg) is range:
            return ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int
        if type(arg) in (list, tuple) and arg:
            x0 = arg[0]
            t0 = type(x0)
            if t0 is int:
                return ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int
            if t0 is float:
                return ArithmeticSemantics.IEEE_F64, IntBounds.unbounded(), float
            return ArithmeticSemantics.UNKNOWN, IntBounds.unbounded(), t0
        if type(arg) in (bytes, bytearray):
            return ArithmeticSemantics.BOUNDED_I64, IntBounds(0, 255), int
        if type(arg) is str:
            return ArithmeticSemantics.UNKNOWN, IntBounds.unbounded(), str
    if source.semantics in (ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOUNDED_I64):
        return ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int
    if source.semantics == ArithmeticSemantics.IEEE_F64:
        return ArithmeticSemantics.IEEE_F64, IntBounds.unbounded(), float
    return ArithmeticSemantics.UNKNOWN, IntBounds.unbounded(), None


def _norm_insts(code: types.CodeType) -> list[NormInst]:
    result = []
    for ins in normalize_bytecode(code):
        if ins.opname == "NOP":
            continue
        if result and sys.version_info >= (3, 13):
            prev = result[-1].opname
            # 3.13 split MAKE_FUNCTION's closure flag into an adjacent opcode.
            if prev == "MAKE_FUNCTION" and ins.opname == "SET_FUNCTION_ATTRIBUTE" and ins.arg == 8:
                continue
            # Inlined comprehensions repeat GET_ITER on 3.13 and move it
            # past the saved locals on 3.15.
            if (ins.opname == "GET_ITER" and len(result) >= 5 and prev == "SWAP"
                    and result[-2].opname == "BUILD_LIST" and result[-3].opname == "SWAP"):
                start = len(result) - 3
                while start and result[start-1].opname in ("LOAD_FAST_AND_CLEAR", "MAKE_CELL"):
                    start -= 1
                if start and start < len(result) - 3:
                    if result[start-1].opname == "GET_ITER":
                        continue
                    if sys.version_info >= (3, 15):
                        result.insert(start, ins)
                        continue
            # 3.15 moved genexpr iterator acquisition into the child.
            if sys.version_info >= (3, 15) and ins.opname == "CALL" and ins.arg == 0:
                for j in range(len(result)-1, max(0, len(result)-12), -1):
                    op = result[j]
                    if op.opname == "GET_ITER" or (op.opname == "CALL" and op.arg == 0):
                        break
                    if op.opname == "MAKE_FUNCTION":
                        child = result[j-1].argval
                        if type(child) is types.CodeType and child.co_name == "<genexpr>":
                            result.append(NormInst(ins.offset, "GET_ITER"))
                        break
            # END_FOR cleanup consumes the exhausted iterator in a separate op.
            if prev == "END_FOR" and ins.opname == ("POP_TOP" if sys.version_info < (3, 14) else "POP_ITER"):
                continue
        result.append(ins)
    return result


def _is_clean_code(code: types.CodeType, max_bytes: int = 768) -> bool:
    if (
        len(code.co_code) > max_bytes
        or code.co_kwonlyargcount != 0
        or code.co_flags & _BAD_CODE_FLAGS
    ):
        return False
    return True


def _eval_pure_expr_slice(
    insts: list[NormInst],
    env: dict[str, Any],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
    receiver_types: dict[str, type] | None = None,
) -> tuple[SemExpr, dict[str, Any]]:
    """Symbolically evaluate a straight-line expression/assignment slice into a `SemExpr`."""
    local_env = dict(env)
    stack: list[Any] = []
    rtypes = receiver_types or {}
    idx = 0
    n = len(insts)

    while idx < n:
        ins = insts[idx]
        op = ins.opname
        idx += 1

        if op == "PUSH_NULL":
            stack.append(_NULL_MARKER)
        elif op == "POP_TOP":
            if not stack:
                raise AnalysisDecline("POP_TOP underflow")
            stack.pop()
        elif op == "COPY":
            k = int(ins.arg or 1)
            if k <= 0 or k > len(stack):
                raise AnalysisDecline("COPY")
            stack.append(stack[-k])
        elif op == "SWAP":
            k = int(ins.arg or 2)
            if k <= 0 or k > len(stack):
                raise AnalysisDecline("SWAP")
            stack[-1], stack[-k] = stack[-k], stack[-1]
        elif op == "LOAD_CONST":
            v = ins.argval
            if type(v) in (int, float, bool, str, bytes, type(None)):
                stack.append(SemConst.make(v))
            else:
                raise AnalysisDecline(f"unsupported const {type(v)}")
        elif op in ("LOAD_FAST", "LOAD_DEREF"):
            name = ins.argval
            if name not in local_env:
                raise AnalysisDecline(f"unbound {name}")
            stack.append(local_env[name])
        elif op == "STORE_FAST":
            if not stack:
                raise AnalysisDecline("STORE_FAST underflow")
            local_env[ins.argval] = stack.pop()
        elif op == "LOAD_GLOBAL":
            gname = ins.argval
            if ins.push_null and CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
            ref = analyzer._resolve_global(gname, f_globals, f_builtins, guards)
            stack.append(ref)
            if ins.push_null and not CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
        elif op == "LOAD_ATTR":
            if not stack:
                raise AnalysisDecline("LOAD_ATTR underflow")
            obj = stack.pop()
            attr = ins.argval
            if isinstance(obj, _GlobalRef):
                if type(obj.value) is types.ModuleType:
                    val = vars(obj.value).get(attr, _MISSING)
                    if val is _MISSING:
                        raise AnalysisDecline(f"missing attr {attr}")
                    guards.watch_global(vars(obj.value), attr, val)
                    if ins.push_null:
                        ref = _GlobalRef(f"{obj.name}.{attr}", val, vars(obj.value))
                        if CALL_NULL_BEFORE_CALLABLE:
                            stack.append(_NULL_MARKER)
                            stack.append(ref)
                        else:
                            stack.append(ref)
                            stack.append(_NULL_MARKER)
                    elif type(val) in (int, float, bool):
                        stack.append(SemConst.make(val))
                    else:
                        raise AnalysisDecline("unsupported module attr")
                elif type(obj.value) is type and ins.push_null:
                    cls = obj.value
                    # Resolve plain function or @staticmethod from MRO __dict__ safely
                    raw = _MISSING
                    for base in cls.__mro__:
                        if attr in base.__dict__:
                            raw = base.__dict__[attr]
                            break
                    fn = raw.__func__ if isinstance(raw, staticmethod) else raw
                    if type(fn) is types.FunctionType:
                        guards.watch_class_method(cls, attr, raw if type(raw) is types.FunctionType else fn)
                        ref = _GlobalRef(f"{obj.name}.{attr}", fn, {})
                        if CALL_NULL_BEFORE_CALLABLE:
                            stack.append(_NULL_MARKER)
                            stack.append(ref)
                        else:
                            stack.append(ref)
                            stack.append(_NULL_MARKER)
                    else:
                        raise AnalysisDecline("unsupported class attr")
                else:
                    raise AnalysisDecline("unsupported global attr")
            elif isinstance(obj, SemExpr) and not ins.push_null:
                rtype = rtypes.get(obj.name) if isinstance(obj, SemVar) else None
                stack.append(
                    SemFieldAccess(
                        base=obj, path=(attr,), is_attr=True, receiver_type=rtype,
                        effects=obj.effects | EffectMask.MAY_RAISE_INDEX,
                    )
                )
            elif isinstance(obj, SemExpr) and ins.push_null:
                stack.append(_MethodRef(attr))
                stack.append(obj)
            else:
                raise AnalysisDecline(f"unsupported LOAD_ATTR {attr}")
        elif op == "BINARY_SUBSCR":
            if len(stack) < 2:
                raise AnalysisDecline("BINARY_SUBSCR underflow")
            index = stack.pop()
            base = stack.pop()
            if not isinstance(base, SemExpr):
                raise AnalysisDecline("non-expr subscript base")
            if isinstance(index, _SliceExpr):
                stack.append(SemCall(callee_name="__slice__", args=(base, index.start or SemConst.make(None), index.stop or SemConst.make(None)), effects=base.effects))
            elif isinstance(index, SemExpr):
                elem_sem, elem_bounds, _ = _infer_elem_semantics(base, sample_args)
                if isinstance(index, SemConst) and type(index.value) in (str, int) and isinstance(base, SemVar):
                    stack.append(
                        SemFieldAccess(
                            base=base, path=(index.value,), is_attr=False,
                            semantics=elem_sem, bounds=elem_bounds,
                            effects=base.effects | EffectMask.MAY_RAISE_INDEX,
                        )
                    )
                else:
                    stack.append(
                        SemSubscript(
                            base=base, index=index, semantics=elem_sem, bounds=elem_bounds,
                            effects=base.effects | index.effects | EffectMask.MAY_RAISE_INDEX,
                        )
                    )
            else:
                raise AnalysisDecline("unsupported subscript index")
        elif op == "BINARY_SLICE":
            if len(stack) < 3:
                raise AnalysisDecline("BINARY_SLICE underflow")
            stop = stack.pop()
            start = stack.pop()
            base = stack.pop()
            if not (isinstance(base, SemExpr) and isinstance(start, SemExpr) and isinstance(stop, SemExpr)):
                raise AnalysisDecline("non-expr slice")
            stack.append(SemCall(callee_name="__slice__", args=(base, start, stop), effects=base.effects | start.effects | stop.effects))
        elif op == "BUILD_SLICE":
            cnt = int(ins.arg or 2)
            if cnt == 2 and len(stack) >= 2:
                stop = stack.pop()
                start = stack.pop()
                stack.append(_SliceExpr(start, stop))
            else:
                raise AnalysisDecline("unsupported BUILD_SLICE")
        elif op == "BINARY_OP":
            if len(stack) < 2:
                raise AnalysisDecline("BINARY_OP underflow")
            right = stack.pop()
            left = stack.pop()
            if not (isinstance(left, SemExpr) and isinstance(right, SemExpr)):
                raise AnalysisDecline("non-expr binop")
            raw_op = _INPLACE_STRIP.get(ins.argrepr, ins.argrepr)
            sem, forder, bounds = _combine_semantics(raw_op, left, right)
            op_eff = left.effects | right.effects
            if raw_op in ("/", "//", "%", "**", "<<", ">>"):
                op_eff |= EffectMask.MAY_RAISE_ARITH
            stack.append(
                SemBinOp(
                    op=raw_op, left=left, right=right, semantics=sem,
                    bounds=bounds, effects=op_eff, float_order=forder,
                    modulus=int(right.value) if (raw_op == "%" and sem == ArithmeticSemantics.MODULAR_INT and isinstance(right, SemConst)) else None,
                )
            )
        elif op in ("UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT", "UNARY_NOT"):
            if not stack or not isinstance(stack[-1], SemExpr):
                raise AnalysisDecline(f"unary {op}")
            x = stack.pop()
            uop = {"UNARY_NEGATIVE": "neg", "UNARY_POSITIVE": "pos", "UNARY_INVERT": "invert", "UNARY_NOT": "not"}[op]
            sem = ArithmeticSemantics.BOOL if uop == "not" else x.semantics
            b = IntBounds(0, 1) if uop == "not" else (x.bounds.neg() if uop == "neg" else x.bounds)
            stack.append(SemUnaryOp(op=uop, operand=x, semantics=sem, bounds=b, effects=x.effects))
        elif op == "TO_BOOL":
            if not stack or not isinstance(stack[-1], SemExpr):
                raise AnalysisDecline("TO_BOOL")
            x = stack.pop()
            if x.semantics == ArithmeticSemantics.BOOL:
                stack.append(x)
            else:
                stack.append(SemUnaryOp(op="to_bool", operand=x, semantics=ArithmeticSemantics.BOOL, bounds=IntBounds(0, 1), effects=x.effects))
        elif op == "COMPARE_OP":
            if len(stack) < 2:
                raise AnalysisDecline("COMPARE_OP underflow")
            right = stack.pop()
            left = stack.pop()
            if not (isinstance(left, SemExpr) and isinstance(right, SemExpr)):
                raise AnalysisDecline("non-expr compare")
            cmp_op = str(ins.argval if isinstance(ins.argval, str) else ins.argrepr).strip()
            if cmp_op.startswith("bool(") and cmp_op.endswith(")"):
                cmp_op = cmp_op[5:-1]
            stack.append(SemCompare(op=cmp_op, left=left, right=right, effects=left.effects | right.effects))
        elif op == "IS_OP":
            if len(stack) < 2:
                raise AnalysisDecline("IS_OP")
            right = stack.pop()
            left = stack.pop()
            cmp_op = "is not" if ins.arg else "is"
            stack.append(SemCompare(op=cmp_op, left=left, right=right, effects=left.effects | right.effects))
        elif op == "CALL":
            nargs = int(ins.arg or 0)
            callee, self_obj, call_args = _extract_call_parts(stack, nargs)
            if not all(isinstance(a, SemExpr) for a in call_args):
                raise AnalysisDecline("non-expr call arg")
            rtype = None
            if isinstance(self_obj, SemVar):
                rtype = rtypes.get(self_obj.name)
            elif isinstance(self_obj, SemParam) and 0 <= self_obj.index < len(sample_args):
                rtype = type(sample_args[self_obj.index])
            res = analyzer._handle_call(callee, self_obj, call_args, guards, depth=0, receiver_type=rtype)
            stack.append(res)
        elif op == "UNPACK_SEQUENCE":
            raise AnalysisDecline("unpack outside loop header")
        else:
            raise AnalysisDecline(f"unsupported expr op {op}")

    if len(stack) != 1 or not isinstance(stack[0], SemExpr):
        raise AnalysisDecline(f"expected single expr on stack, got {len(stack)}")
    return stack[0], local_env


def _lift_iter_source(
    insts: list[NormInst],
    env: dict[str, Any],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
) -> _IterSpec:
    """Parse instructions producing an iterable right before `GET_ITER`."""
    while insts and insts[0].opname in ("RESUME", "MAKE_CELL", "COPY_FREE_VARS", "NOP"):
        insts = insts[1:]
    if len(insts) == 1 and insts[0].opname in ("LOAD_FAST", "LOAD_DEREF"):
        v = env.get(insts[0].argval)
        if isinstance(v, SemExpr):
            return _IterSpec("seq", (v,))
        raise AnalysisDecline("unknown iter local")

    # Check for range(...), zip(a, b), enumerate(a), d.values(), d.keys()
    if insts and insts[-1].opname == "CALL":
        # Find leading LOAD_GLOBAL
        start = 0
        if insts[0].opname == "PUSH_NULL":
            start = 1
        if start < len(insts) and insts[start].opname == "LOAD_GLOBAL":
            gname = insts[start].argval
            arg_insts = insts[start + 1 : -1]
            # Remove trailing PUSH_NULL on 3.13+ right after LOAD_GLOBAL
            if arg_insts and arg_insts[0].opname == "PUSH_NULL":
                arg_insts = arg_insts[1:]
            nargs = int(insts[-1].arg or 0)
            if gname == "range" and 1 <= nargs <= 3:
                if not guards.watch_builtin("range", f_globals, f_builtins):
                    raise AnalysisDecline("shadowed range")
                arg_exprs = _eval_arg_list(arg_insts, nargs, env, f_globals, f_builtins, guards, analyzer, sample_args)
                if nargs == 1:
                    return _IterSpec("range", (), SemConst.make(0), arg_exprs[0], SemConst.make(1))
                if nargs == 2:
                    return _IterSpec("range", (), arg_exprs[0], arg_exprs[1], SemConst.make(1))
                return _IterSpec("range", (), arg_exprs[0], arg_exprs[1], arg_exprs[2])
            if gname == "zip" and nargs == 2:
                if not guards.watch_builtin("zip", f_globals, f_builtins):
                    raise AnalysisDecline("shadowed zip")
                arg_exprs = _eval_arg_list(arg_insts, 2, env, f_globals, f_builtins, guards, analyzer, sample_args)
                return _IterSpec("zip", tuple(arg_exprs))
            if gname == "enumerate" and nargs == 1:
                if not guards.watch_builtin("enumerate", f_globals, f_builtins):
                    raise AnalysisDecline("shadowed enumerate")
                arg_exprs = _eval_arg_list(arg_insts, 1, env, f_globals, f_builtins, guards, analyzer, sample_args)
                return _IterSpec("enumerate", tuple(arg_exprs))
    raise AnalysisDecline("unsupported iter source")


def _eval_arg_list(
    insts: list[NormInst],
    nargs: int,
    env: dict[str, Any],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
) -> list[SemExpr]:
    """Symbolically evaluate `insts` expecting exactly `nargs` SemExprs on the stack."""
    stack: list[Any] = []
    local_env = dict(env)
    for ins in insts:
        op = ins.opname
        if op == "PUSH_NULL":
            stack.append(_NULL_MARKER)
        elif op == "LOAD_CONST":
            stack.append(SemConst.make(ins.argval))
        elif op in ("LOAD_FAST", "LOAD_DEREF"):
            if ins.argval not in local_env:
                raise AnalysisDecline(f"unbound {ins.argval}")
            stack.append(local_env[ins.argval])
        elif op == "LOAD_GLOBAL":
            if ins.push_null and CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
            stack.append(analyzer._resolve_global(ins.argval, f_globals, f_builtins, guards))
            if ins.push_null and not CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
        elif op == "BINARY_OP":
            r = stack.pop()
            l = stack.pop()
            raw_op = _INPLACE_STRIP.get(ins.argrepr, ins.argrepr)
            sem, forder, bounds = _combine_semantics(raw_op, l, r)
            stack.append(SemBinOp(op=raw_op, left=l, right=r, semantics=sem, bounds=bounds, float_order=forder))
        elif op == "CALL":
            na = int(ins.arg or 0)
            callee, self_obj, cargs = _extract_call_parts(stack, na)
            stack.append(analyzer._handle_call(callee, self_obj, cargs, guards, depth=0, receiver_type=None))
        else:
            raise AnalysisDecline(f"unsupported iter arg op {op}")
    if len(stack) != nargs or not all(isinstance(x, SemExpr) for x in stack):
        raise AnalysisDecline("iter arg stack mismatch")
    return stack


def _bind_loop_target(
    body: list[NormInst],
    iter_spec: _IterSpec,
    domain_id: int,
    sample_args: tuple[Any, ...],
) -> tuple[dict[str, SemVar], tuple[str, ...], int, dict[str, type]]:
    """Parse loop target `STORE_FAST x` or `UNPACK_SEQUENCE k; STORE_FAST ...` at start of loop body."""
    if not body:
        raise AnalysisDecline("empty loop body")
    rtypes: dict[str, type] = {}
    if body[0].opname in ("STORE_FAST", "STORE_DEREF"):
        vname = body[0].argval
        if iter_spec.kind == "range":
            sem, bounds, rtype = ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int
            role = "index"
        else:
            sem, bounds, rtype = _infer_elem_semantics(iter_spec.sources[0], sample_args)
            role = "elem"
        if rtype is not None:
            rtypes[vname] = rtype
        sv = SemVar(name=vname, domain_id=domain_id, role=role, semantics=sem, bounds=bounds)
        return {vname: sv}, (vname,), 1, rtypes

    if body[0].opname == "UNPACK_SEQUENCE":
        width = int(body[0].arg or 0)
        if not (2 <= width <= 4) or len(body) <= width:
            raise AnalysisDecline("unsupported unpack width")
        stores = body[1 : 1 + width]
        if any(s.opname not in ("STORE_FAST", "STORE_DEREF", "POP_TOP") for s in stores):
            raise AnalysisDecline("non-STORE_FAST/DEREF unpack target")
        bindings: dict[str, SemVar] = {}
        names: list[str] = []
        for pos, st in enumerate(stores):
            if st.opname == "POP_TOP":
                names.append(f"_ign_{pos}")
                continue
            vname = st.argval
            names.append(vname)
            if iter_spec.kind == "zip" and pos < len(iter_spec.sources):
                sem, bounds, rtype = _infer_elem_semantics(iter_spec.sources[pos], sample_args)
                role = "elem" if pos == 0 else "weight"
            elif iter_spec.kind == "enumerate":
                if pos == 0:
                    sem, bounds, rtype, role = ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int, "index"
                else:
                    sem, bounds, rtype = _infer_elem_semantics(iter_spec.sources[0], sample_args)
                    role = "elem"
            else:
                # Tuple elements from a sequence of tuples
                sem, bounds, rtype = ArithmeticSemantics.UNKNOWN, IntBounds.unbounded(), None
                if isinstance(iter_spec.sources[0], SemParam) and 0 <= iter_spec.sources[0].index < len(sample_args):
                    seq = sample_args[iter_spec.sources[0].index]
                    if type(seq) in (list, tuple) and seq and type(seq[0]) is tuple and pos < len(seq[0]):
                        el = seq[0][pos]
                        if type(el) is int:
                            sem, bounds, rtype = ArithmeticSemantics.EXACT_INT, IntBounds.i64(), int
                        elif type(el) is float:
                            sem, bounds, rtype = ArithmeticSemantics.IEEE_F64, IntBounds.unbounded(), float
                        else:
                            rtype = type(el)
                role = "key" if pos == 0 else "value"
            if rtype is not None:
                rtypes[vname] = rtype
            bindings[vname] = SemVar(name=vname, domain_id=domain_id, role=role, semantics=sem, bounds=bounds)
        return bindings, tuple(names), 1 + width, rtypes

    raise AnalysisDecline(f"unsupported loop target op {body[0].opname}")


def _split_filter_body(
    body: list[NormInst],
    loop_head_offset: int,
) -> tuple[list[NormInst] | None, list[NormInst]]:
    """Detect optional leading `if pred: continue` / `if not pred: continue` filter in loop body."""
    for i, ins in enumerate(body):
        if ins.opname in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE"):
            tgt = int(ins.argval)
            # In comprehensions/generators/loops, filter jumps to loop header or JUMP_BACKWARD
            if tgt == loop_head_offset or (
                body[-1].offset >= 0 and tgt >= body[-1].offset
            ):
                if ins.opname == "POP_JUMP_IF_FALSE":
                    return body[:i], body[i + 1 :]
                # POP_JUMP_IF_TRUE -> negated predicate
                return body[:i] + [NormInst(-1, "UNARY_NOT")], body[i + 1 :]
            # `if pred: continue` -> POP_JUMP_IF_FALSE skip; JUMP_BACKWARD header
            if i + 1 < len(body) and body[i + 1].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
                if int(body[i + 1].argval) == loop_head_offset and i + 2 < len(body) and body[i + 2].offset == tgt:
                    if ins.opname == "POP_JUMP_IF_FALSE":
                        return body[:i] + [NormInst(-1, "UNARY_NOT")], body[i + 2 :]
                    return body[:i], body[i + 2 :]
            break
    return None, body


def lift_to_semantic_ir(
    code: types.CodeType,
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    funcobj: types.FunctionType | None = None,
    budget: SemanticBudget | None = None,
) -> SemanticFunction | None:
    """Attempt to lift an unmodified Python function into a Guarded `SemanticFunction`.

    Returns `None` conservatively whenever any operation, effect, or guard cannot
    be soundly proved within `budget`.
    """
    if not _is_clean_code(code) or code.co_argcount != len(sample_args) or len(sample_args) > 8:
        return None
    if type(f_globals) is not dict or type(f_builtins) is not dict:
        return None

    b = budget or SemanticBudget()
    guards = GuardSet()
    guards.arg_types = tuple(type(a) for a in sample_args)
    analyzer = InterproceduralAnalyzer(b)

    # Guard outer closure cells if present
    env: dict[str, Any] = {}
    params: list[SemParam] = []
    for i in range(code.co_argcount):
        pname = code.co_varnames[i]
        ty, sem, bounds = _param_semantics(sample_args[i])
        p = SemParam(index=i, name=pname, ty=ty, semantics=sem, bounds=bounds)
        params.append(p)
        env[pname] = p

    if code.co_freevars:
        if funcobj is None or not funcobj.__closure__ or len(funcobj.__closure__) != len(code.co_freevars):
            return None
        for fname, cell in zip(code.co_freevars, funcobj.__closure__):
            try:
                cval = cell.cell_contents
            except ValueError:
                return None
            guards.watch_cell(cell, cval)
            if type(cval) in (int, float, bool):
                env[fname] = SemConst.make(cval)
            elif type(cval) is types.FunctionType:
                env[fname] = _GlobalRef(fname, cval, {})
            else:
                return None

    insts = _norm_insts(code)
    if not insts or len(insts) > 220:
        return None

    qual = getattr(code, "co_qualname", code.co_name)

    # Try structured semantic lift strategies in order of specificity:
    # 1. Single-domain generator / PEP 709 comprehension sum (`sum(f(x) for x in ... [if p(x)])`)
    # 2. Two-domain nested batch (`[sum(f(v, q) for v in ... [if p]) for q in ...]` or nested loops)
    # 3. Single-domain explicit accumulation loop (`total = seed; for x in ...: total += f(x)`)
    # 4. Sliding-window DP / range-query comprehension (`[max(xs[i:i+k]) ...]`, `[sum(xs[lo:hi]) ...]`)
    # 5. Generalized convolution / correlation nested loop (`out[i+j] += f(a[i], b[j])`)
    # 6. Generalized group-by / prefix scan / map-filter comprehension
    # 7. Bit-parallel / discrete math (SOS zeta DP / Hamming distance)
    for lifter in (
        _try_lift_generator_sum,
        _try_lift_pep709_sum,
        _try_lift_nested_batch,
        _try_lift_accum_loop,
        _try_lift_sliding_or_range_query,
        _try_lift_generalized_convolution,
        _try_lift_sos_zeta_dp,
        _try_lift_edit_distance,
        _try_lift_helper_groupby,
        _try_lift_helper_prefix_scan,
        _try_lift_map_filter_comp,
    ):
        local_guards = GuardSet()
        local_guards.merge(guards)
        local_guards.arg_types = guards.arg_types
        analyzer.reset_budget()
        try:
            body = lifter(code, insts, env, sample_args, f_globals, f_builtins, local_guards, analyzer)
        except AnalysisDecline:
            continue
        if body is not None:
            sem = _body_semantics(body)
            eff = getattr(body, "effects", EffectMask.PURE)
            if not eff.is_side_effect_free:
                continue
            return SemanticFunction(
                qualname=qual,
                code=code,
                params=tuple(params),
                body=body,
                guards=local_guards,
                effects=eff,
                semantics=sem,
                inlined_functions=tuple(analyzer.inlined_names),
            )
    return None


def _body_semantics(body: Any) -> ArithmeticSemantics:
    if isinstance(body, SemReduction):
        return body.semantics
    if isinstance(body, SemNestedBatch):
        return _body_semantics(body.inner)
    if isinstance(body, SemExpr):
        return body.semantics
    if isinstance(body, (SemConvolution, SemPrefixScan, SemRangeQueryBatch, SemBitParallel, SemGeometry, SemDP)):
        return getattr(body, "semantics", ArithmeticSemantics.EXACT_INT)
    return ArithmeticSemantics.UNKNOWN


# =============================================================================
# Strategy 1: Generator expression sum `sum(expr for target in iter [if pred])`
#             and 2-stage chained generator fusion!
# =============================================================================


def _try_lift_generator_sum(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemReduction | None:
    if "sum" not in code.co_names:
        return None
    gen_codes = [c for c in code.co_consts if type(c) is types.CodeType and (c.co_flags & 0x20)]
    if not gen_codes or len(gen_codes) > 2:
        return None
    if not guards.watch_builtin("sum", f_globals, f_builtins):
        return None

    # Find `LOAD_GLOBAL sum`, `MAKE_FUNCTION`, `GET_ITER`, `CALL 1`, `CALL 1`, `RETURN_VALUE`
    # Support optional 1-stage chained generator: `g = (e1 for x in xs if p1); return sum(e2 for y in g if p2)`
    local_env = dict(env)
    sum_call_idx = None
    gen_stages: list[_GenExprObj] = []

    i = 0
    n = len(insts)
    while i < n:
        ins = insts[i]
        if ins.opname == "MAKE_FUNCTION":
            # Look back for LOAD_CONST <code>
            code_idx = i - 1
            if code_idx >= 0 and insts[code_idx].opname == "LOAD_CONST" and type(insts[code_idx].argval) is types.CodeType:
                gcode = insts[code_idx].argval
            elif code_idx >= 1 and insts[code_idx - 1].opname == "LOAD_CONST" and type(insts[code_idx - 1].argval) is types.CodeType:
                # CPython 3.11 has qualname const right after code const
                gcode = insts[code_idx - 1].argval
            else:
                raise AnalysisDecline("missing generator code const")

            # Capture freevars if BUILD_TUPLE preceded MAKE_FUNCTION
            freevar_vals: tuple[Any, ...] = ()
            if gcode.co_freevars:
                # Look back for LOAD_CLOSURE / LOAD_FAST
                # Simple case: freevars come from outer params/locals by name
                fvals = []
                for fv in gcode.co_freevars:
                    if fv not in local_env:
                        raise AnalysisDecline(f"missing gen freevar {fv}")
                    fvals.append(local_env[fv])
                freevar_vals = tuple(fvals)

            # Find matching GET_ITER and CALL 1 right after MAKE_FUNCTION
            git = next((j for j in range(i + 1, min(i + 12, n)) if insts[j].opname == "GET_ITER"), None)
            if git is None or git + 1 >= n or insts[git + 1].opname != "CALL":
                raise AnalysisDecline("malformed generator instantiation")
            iter_insts = insts[i + 1 : git]
            # Check if iter_insts loads a previous generator stage!
            if len(iter_insts) == 1 and iter_insts[0].opname == "LOAD_FAST" and isinstance(local_env.get(iter_insts[0].argval), _GenExprObj):
                prev_gen = local_env[iter_insts[0].argval]
                stage = _GenExprObj(gcode, prev_gen.iter_spec, freevar_vals)
                gen_stages.append(stage)
            else:
                iter_spec = _lift_iter_source(iter_insts, local_env, f_globals, f_builtins, guards, analyzer, sample_args)
                stage = _GenExprObj(gcode, iter_spec, freevar_vals)
                gen_stages.append(stage)
            # If followed by STORE_FAST (chained generator variable), store it!
            if git + 2 < n and insts[git + 2].opname == "STORE_FAST":
                local_env[insts[git + 2].argval] = stage
                i = git + 3
                continue
            sum_call_idx = git + 2
            break
        i += 1

    if not gen_stages or sum_call_idx is None:
        return None
    # Verify remaining instructions are `CALL 1` (calling sum) + optional finish + `RETURN_VALUE`
    if sum_call_idx >= n or insts[sum_call_idx].opname != "CALL" or insts[sum_call_idx].arg != 1:
        return None
    tail = insts[sum_call_idx + 1 :]
    finish_op = None
    if len(tail) == 1 and tail[0].opname == "RETURN_VALUE":
        pass
    elif (
        len(tail) == 3
        and tail[0].opname == "LOAD_CONST"
        and tail[0].argval == 0.5
        and tail[1].opname == "BINARY_OP"
        and tail[1].argrepr == "**"
        and tail[2].opname == "RETURN_VALUE"
    ):
        finish_op = "sqrt"
    else:
        return None

    # Now lift the generator body (or fused 2-stage generator chain!)
    base_stage = gen_stages[0]
    for st in gen_stages:
        guards.watched_codes.append(st.code)
    guards.check_gc = True

    elem_expr, pred_expr, domain = _lift_gen_body(
        base_stage, f_globals, f_builtins, guards, analyzer, sample_args, domain_id=0,
    )
    if len(gen_stages) == 2:
        # Fuse second generator stage on top of first stage's (elem_expr, pred_expr)!
        second = gen_stages[1]
        elem_expr, pred2 = _fuse_second_gen_stage(
            second, elem_expr, f_globals, f_builtins, guards, analyzer, sample_args,
        )
        if pred2 is not None:
            if pred_expr is None:
                pred_expr = pred2
            else:
                pred_expr = SemBinOp(op="&", left=pred_expr, right=pred2, semantics=ArithmeticSemantics.BOOL, effects=pred_expr.effects | pred2.effects)

    sem = elem_expr.semantics
    if sem == ArithmeticSemantics.UNKNOWN:
        sem = ArithmeticSemantics.EXACT_INT if domain.kind == "range" else ArithmeticSemantics.UNKNOWN
    if sem == ArithmeticSemantics.BOOL:
        sem = ArithmeticSemantics.EXACT_INT
    forder = FloatOrder.STRICT_LEFT_TO_RIGHT if sem == ArithmeticSemantics.IEEE_F64 else FloatOrder.NOT_APPLICABLE
    return SemReduction(
        op="add",
        domain=domain,
        elem_expr=elem_expr,
        predicate=pred_expr,
        seed=SemConst.make(0),
        semantics=sem,
        float_order=forder,
        laziness=Laziness.IMMEDIATELY_CONSUMED,
        finish_op=finish_op,
        effects=elem_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE),
    )


def _lift_gen_body(
    stage: _GenExprObj,
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
    *,
    domain_id: int,
) -> tuple[SemExpr, SemExpr | None, IterationDomain]:
    ginsts = _norm_insts(stage.code)
    # Find FOR_ITER and YIELD_VALUE
    for_idx = next((i for i, x in enumerate(ginsts) if x.opname == "FOR_ITER"), None)
    yield_idx = next((i for i, x in enumerate(ginsts) if x.opname == "YIELD_VALUE"), None)
    if for_idx is None or yield_idx is None or yield_idx <= for_idx + 1:
        raise AnalysisDecline("malformed generator body")
    # Ensure single loop inside generator
    if any(x.opname == "FOR_ITER" for x in ginsts[for_idx + 1 :]):
        raise AnalysisDecline("nested loop inside single generator")
    body = ginsts[for_idx + 1 : yield_idx]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, stage.iter_spec, domain_id, sample_args)
    gen_env: dict[str, Any] = dict(bindings)
    for fv_name, fv_val in zip(stage.code.co_freevars, stage.freevar_vals):
        gen_env[fv_name] = fv_val

    pred_insts, expr_insts = _split_filter_body(body[next_pos:], ginsts[for_idx].offset)
    pred_expr = None
    if pred_insts is not None:
        pred_expr, _ = _eval_pure_expr_slice(pred_insts, gen_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    elem_expr, _ = _eval_pure_expr_slice(expr_insts, gen_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)

    domain = IterationDomain(
        domain_id=domain_id,
        kind=stage.iter_spec.kind,
        sources=stage.iter_spec.sources,
        start=stage.iter_spec.start,
        stop=stage.iter_spec.stop,
        step=stage.iter_spec.step,
        var_names=var_names,
        order=IterationOrder.ORDERED,
    )
    return elem_expr, pred_expr, domain


def _fuse_second_gen_stage(
    stage: _GenExprObj,
    input_expr: SemExpr,
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
) -> tuple[SemExpr, SemExpr | None]:
    ginsts = _norm_insts(stage.code)
    for_idx = next((i for i, x in enumerate(ginsts) if x.opname == "FOR_ITER"), None)
    yield_idx = next((i for i, x in enumerate(ginsts) if x.opname == "YIELD_VALUE"), None)
    if for_idx is None or yield_idx is None or yield_idx <= for_idx + 1:
        raise AnalysisDecline("malformed 2nd generator stage")
    body = ginsts[for_idx + 1 : yield_idx]
    if body[0].opname != "STORE_FAST":
        raise AnalysisDecline("2nd stage must bind single variable")
    gen_env: dict[str, Any] = {body[0].argval: input_expr}
    for fv_name, fv_val in zip(stage.code.co_freevars, stage.freevar_vals):
        gen_env[fv_name] = fv_val
    pred_insts, expr_insts = _split_filter_body(body[1:], ginsts[for_idx].offset)
    pred_expr = None
    if pred_insts is not None:
        pred_expr, _ = _eval_pure_expr_slice(pred_insts, gen_env, f_globals, f_builtins, guards, analyzer, sample_args)
    out_expr, _ = _eval_pure_expr_slice(expr_insts, gen_env, f_globals, f_builtins, guards, analyzer, sample_args)
    return out_expr, pred_expr


# =============================================================================
# Strategy 2: PEP 709 inlined list comprehension sum `sum([f(x) for x in xs [if p(x)]])`
# =============================================================================


def _try_lift_pep709_sum(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemReduction | None:
    if "sum" not in code.co_names:
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    append_idx = next((i for i, x in enumerate(insts) if x.opname == "LIST_APPEND"), None)
    if len(for_indices) != 1 or append_idx is None:
        return None
    if not guards.watch_builtin("sum", f_globals, f_builtins):
        return None

    for_idx = for_indices[0]
    git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    sum_load = next((j for j in range(git - 1 if git else 0, -1, -1) if insts[j].opname == "LOAD_GLOBAL" and insts[j].argval == "sum"), None)
    if git is None or sum_load is None:
        return None

    iter_start = sum_load + 1
    if iter_start < git and insts[iter_start].opname == "PUSH_NULL":
        iter_start += 1
    iter_spec = _lift_iter_source(insts[iter_start:git], env, f_globals, f_builtins, guards, analyzer, sample_args)

    body = insts[for_idx + 1 : append_idx]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, iter_spec, 0, sample_args)
    loop_env = dict(env)
    loop_env.update(bindings)
    pred_insts, expr_insts = _split_filter_body(body[next_pos:], insts[for_idx].offset)
    pred_expr = None
    if pred_insts is not None:
        pred_expr, _ = _eval_pure_expr_slice(pred_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    elem_expr, _ = _eval_pure_expr_slice(expr_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)

    # Confirm post-loop calls `sum` and returns immediately (ignoring PEP 709 cleanup block after RETURN_VALUE)
    ret_idx = next((j for j in range(append_idx + 1, len(insts)) if insts[j].opname == "RETURN_VALUE"), None)
    if ret_idx is None or ret_idx < 2 or insts[ret_idx - 1].opname != "CALL" or insts[ret_idx - 1].arg != 1:
        return None

    sem = elem_expr.semantics
    if sem == ArithmeticSemantics.BOOL:
        sem = ArithmeticSemantics.EXACT_INT
    forder = FloatOrder.STRICT_LEFT_TO_RIGHT if sem == ArithmeticSemantics.IEEE_F64 else FloatOrder.NOT_APPLICABLE
    domain = IterationDomain(
        domain_id=0, kind=iter_spec.kind, sources=iter_spec.sources,
        start=iter_spec.start, stop=iter_spec.stop, step=iter_spec.step,
        var_names=var_names, order=IterationOrder.ORDERED,
    )
    return SemReduction(
        op="add", domain=domain, elem_expr=elem_expr, predicate=pred_expr,
        seed=SemConst.make(0), semantics=sem, float_order=forder,
        laziness=Laziness.EAGER,
        effects=elem_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE),
    )


# =============================================================================
# Strategy 3: Two-domain nested batch `[sum(f(v, q) for v in xs [if p]) for q in qs]`
#             and explicit nested `for` accumulation loops
# =============================================================================


def _try_lift_nested_batch(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemNestedBatch | SemGeometry | None:
    if len(sample_args) not in (2, 3):
        return None

    # Case 3a: Outer PEP 709 list comprehension over `qs`, inner `sum(<genexpr>)` over `xs`
    gen_codes = [c for c in code.co_consts if type(c) is types.CodeType and (c.co_flags & 0x20)]
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]

    if len(gen_codes) == 1 and len(for_indices) == 1 and "sum" in code.co_names:
        if not guards.watch_builtin("sum", f_globals, f_builtins):
            return None
        for_idx = for_indices[0]
        git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
        if git is None:
            return None
        outer_iter = _lift_iter_source(insts[:git], env, f_globals, f_builtins, guards, analyzer, sample_args)
        # Find outer target store right after FOR_ITER
        outer_body = insts[for_idx + 1 :]
        outer_bind, outer_names, next_pos, _ = _bind_loop_target(outer_body, outer_iter, 1, sample_args)
        # Re-tag outer vars with role="query"
        q_env = dict(env)
        for k, v in outer_bind.items():
            q_env[k] = SemVar(name=v.name, domain_id=1, role="query", semantics=v.semantics, bounds=v.bounds)

        # Locate inner MAKE_FUNCTION + GET_ITER + CALL
        inner_slice = outer_body[next_pos:]
        mk = next((j for j, x in enumerate(inner_slice) if x.opname == "MAKE_FUNCTION"), None)
        ig = next((j for j in range(mk + 1 if mk is not None else 0, len(inner_slice)) if inner_slice[j].opname == "GET_ITER"), None)
        if mk is None or ig is None:
            return None
        gcode = gen_codes[0]
        fvals = []
        for fv in gcode.co_freevars:
            if fv not in q_env:
                raise AnalysisDecline(f"missing inner gen freevar {fv}")
            fvals.append(q_env[fv])
        inner_iter = _lift_iter_source(inner_slice[mk + 1 : ig], q_env, f_globals, f_builtins, guards, analyzer, sample_args)
        stage = _GenExprObj(gcode, inner_iter, tuple(fvals))
        guards.watched_codes.append(gcode)
        guards.check_gc = True

        elem_expr, pred_expr, inner_dom = _lift_gen_body(
            stage, f_globals, f_builtins, guards, analyzer, sample_args, domain_id=0,
        )
        outer_dom = IterationDomain(
            domain_id=1, kind=outer_iter.kind, sources=outer_iter.sources,
            start=outer_iter.start, stop=outer_iter.stop, step=outer_iter.step,
            var_names=outer_names, order=IterationOrder.ORDERED,
        )
        # Check for 2D geometry range count: `[sum((px - qx)**2 + (py - qy)**2 <= r2 for px, py in pts) for qx, qy in qs]`
        geom = _detect_2d_range_count(elem_expr, pred_expr, inner_dom, outer_dom, sample_args)
        if geom is not None:
            return geom

        sem = elem_expr.semantics
        if sem == ArithmeticSemantics.BOOL:
            sem = ArithmeticSemantics.EXACT_INT
        inner_red = SemReduction(
            op="add", domain=inner_dom, elem_expr=elem_expr, predicate=pred_expr,
            seed=SemConst.make(0), semantics=sem,
            float_order=FloatOrder.STRICT_LEFT_TO_RIGHT if sem == ArithmeticSemantics.IEEE_F64 else FloatOrder.NOT_APPLICABLE,
            laziness=Laziness.IMMEDIATELY_CONSUMED,
            effects=elem_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE),
        )
        return SemNestedBatch(outer_domain=outer_dom, inner=inner_red, container="list", effects=inner_red.effects | EffectMask.ALLOCATES_LOCAL)

    # Case 3b: Explicit nested `for` loops:
    #   out = []
    #   for q in qs:
    #       total = 0
    #       for v in xs:
    #           total += f(v, q)
    #       out.append(total)
    #   return out
    if len(for_indices) == 2 and not gen_codes and "append" in code.co_names:
        f0, f1 = for_indices
        git0 = next((j for j in range(f0 - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
        git1 = next((j for j in range(f1 - 1, f0, -1) if insts[j].opname == "GET_ITER"), None)
        if git0 is None or git1 is None:
            return None
        # Check prefix builds empty list `out = []`
        pre_env = dict(env)
        out_name = None
        i = 0
        while i < git0:
            if insts[i].opname == "BUILD_LIST" and insts[i].arg == 0 and i + 1 < git0 and insts[i + 1].opname == "STORE_FAST":
                out_name = insts[i + 1].argval
                i += 2
                break
            i += 1
        if out_name is None:
            return None
        outer_iter = _lift_iter_source(insts[i:git0], pre_env, f_globals, f_builtins, guards, analyzer, sample_args)
        outer_bind, outer_names, next0, _ = _bind_loop_target(insts[f0 + 1 : git1], outer_iter, 1, sample_args)
        q_env = dict(pre_env)
        for k, v in outer_bind.items():
            q_env[k] = SemVar(name=v.name, domain_id=1, role="query", semantics=v.semantics, bounds=v.bounds)

        # Find `total = seed` between outer target and inner GET_ITER
        mid = insts[f0 + 1 + next0 : git1]
        acc_name = None
        seed_expr = None
        iter1_start = 0
        if len(mid) >= 2 and mid[0].opname == "LOAD_CONST" and mid[1].opname == "STORE_FAST":
            seed_expr = SemConst.make(mid[0].argval)
            acc_name = mid[1].argval
            iter1_start = 2
        if acc_name is None or seed_expr is None:
            return None
        inner_iter = _lift_iter_source(mid[iter1_start:], q_env, f_globals, f_builtins, guards, analyzer, sample_args)

        # Find inner back-jump
        jb1 = next((j for j in range(f1 + 1, len(insts)) if insts[j].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and int(insts[j].argval) == insts[f1].offset), None)
        if jb1 is None:
            return None
        inner_body = insts[f1 + 1 : jb1]
        inner_bind, inner_names, next1, inner_rtypes = _bind_loop_target(inner_body, inner_iter, 0, sample_args)
        inner_env = dict(q_env)
        inner_env.update(inner_bind)

        pred_insts, update_insts = _split_filter_body(inner_body[next1:], insts[f1].offset)
        pred_expr = None
        if pred_insts is not None:
            pred_expr, _ = _eval_pure_expr_slice(pred_insts, inner_env, f_globals, f_builtins, guards, analyzer, sample_args, inner_rtypes)
        elem_expr, red_op = _parse_accum_update(update_insts, acc_name, inner_env, f_globals, f_builtins, guards, analyzer, sample_args, inner_rtypes)
        if red_op != "add":
            return None

        # Verify `out.append(acc_name)` and `return out`
        post = insts[jb1 + 1 :]
        if not any(x.opname == "LOAD_ATTR" and x.argval == "append" for x in post):
            return None
        if len(post) < 2 or post[-1].opname != "RETURN_VALUE" or post[-2].opname != "LOAD_FAST" or post[-2].argval != out_name:
            return None

        inner_dom = IterationDomain(
            domain_id=0, kind=inner_iter.kind, sources=inner_iter.sources,
            start=inner_iter.start, stop=inner_iter.stop, step=inner_iter.step,
            var_names=inner_names, order=IterationOrder.ORDERED,
        )
        outer_dom = IterationDomain(
            domain_id=1, kind=outer_iter.kind, sources=outer_iter.sources,
            start=outer_iter.start, stop=outer_iter.stop, step=outer_iter.step,
            var_names=outer_names, order=IterationOrder.ORDERED,
        )
        sem = elem_expr.semantics
        if sem == ArithmeticSemantics.BOOL:
            sem = ArithmeticSemantics.EXACT_INT
        inner_red = SemReduction(
            op="add", domain=inner_dom, elem_expr=elem_expr, predicate=pred_expr,
            seed=seed_expr, semantics=sem,
            float_order=FloatOrder.STRICT_LEFT_TO_RIGHT if sem == ArithmeticSemantics.IEEE_F64 else FloatOrder.NOT_APPLICABLE,
            effects=elem_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE),
        )
        return SemNestedBatch(outer_domain=outer_dom, inner=inner_red, container="list", effects=inner_red.effects | EffectMask.ALLOCATES_LOCAL)

    return None


def _detect_2d_range_count(
    elem_expr: SemExpr,
    pred_expr: SemExpr | None,
    inner_dom: IterationDomain,
    outer_dom: IterationDomain,
    sample_args: tuple[Any, ...],
) -> SemGeometry | None:
    """Detect 2D spatial radius query count:
    `[sum(1 for px, py in pts if (px - qx)**2 + (py - qy)**2 <= r2) for qx, qy in qs]`
    or `[sum((px - qx)**2 + (py - qy)**2 <= r2 for px, py in pts) for qx, qy in qs]`.
    """
    if len(sample_args) != 3 or len(inner_dom.var_names) != 2 or len(outer_dom.var_names) != 2:
        return None
    if inner_dom.kind != "seq" or outer_dom.kind != "seq":
        return None
    cmp_node: SemCompare | None = None
    if isinstance(elem_expr, SemCompare) and elem_expr.op in ("<=", "<") and pred_expr is None:
        cmp_node = elem_expr
    elif isinstance(elem_expr, SemConst) and elem_expr.value == 1 and isinstance(pred_expr, SemCompare) and pred_expr.op in ("<=", "<"):
        cmp_node = pred_expr
    if cmp_node is None or cmp_node.op != "<=":
        return None
    # Check RHS is radius_sq (param 2 or const or param2 ** 2)
    rhs = cmp_node.right
    lhs = cmp_node.left
    # Verify LHS is sum of two squared differences of (px - qx) and (py - qy)
    if not (isinstance(lhs, SemBinOp) and lhs.op == "+"):
        return None
    px, py = inner_dom.var_names
    qx, qy = outer_dom.var_names
    if _is_sq_diff(lhs.left, px, qx) and _is_sq_diff(lhs.right, py, qy):
        return SemGeometry(op="range_count_2d", points=inner_dom.sources[0], queries=outer_dom.sources[0], radius_sq=rhs)
    if _is_sq_diff(lhs.left, py, qy) and _is_sq_diff(lhs.right, px, qx):
        return SemGeometry(op="range_count_2d", points=inner_dom.sources[0], queries=outer_dom.sources[0], radius_sq=rhs)
    return None


def _is_sq_diff(expr: SemExpr, a_name: str, b_name: str) -> bool:
    def _is_diff(e: SemExpr) -> bool:
        if isinstance(e, SemBinOp) and e.op == "-":
            ln = e.left.name if isinstance(e.left, SemVar) else None
            rn = e.right.name if isinstance(e.right, SemVar) else None
            return {ln, rn} == {a_name, b_name}
        return False

    if isinstance(expr, SemBinOp) and expr.op == "**" and isinstance(expr.right, SemConst) and expr.right.value in (2, 2.0):
        return _is_diff(expr.left)
    if isinstance(expr, SemBinOp) and expr.op == "*" and expr.left == expr.right:
        return _is_diff(expr.left)
    return False


# =============================================================================
# Strategy 4: Explicit single-domain accumulation loop `total = seed; for x in ...: total += f(x)`
# =============================================================================


def _parse_accum_update(
    update_insts: list[NormInst],
    acc_name: str,
    loop_env: dict[str, Any],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
    sample_args: tuple[Any, ...],
    rtypes: dict[str, type],
) -> tuple[SemExpr, str]:
    """Parse loop body ending in `acc = acc <op> expr` (with arbitrary leading local temp stores)."""
    if len(update_insts) < 4 or update_insts[-1].opname != "STORE_FAST" or update_insts[-1].argval != acc_name:
        raise AnalysisDecline("loop body does not store accumulator")
    if update_insts[-2].opname != "BINARY_OP":
        raise AnalysisDecline("accumulator update is not binary op")
    raw_op = _INPLACE_STRIP.get(update_insts[-2].argrepr, update_insts[-2].argrepr)
    op_map = {"+": "add", "*": "mul", "^": "bitxor", "&": "bitand", "|": "bitor"}
    if raw_op not in op_map:
        raise AnalysisDecline(f"unsupported accum op {raw_op}")

    # Evaluate everything before `STORE_FAST acc_name` with a sentinel for `acc_name`
    acc_sym = SemVar(name="__ACC__", domain_id=-99, role="acc", semantics=ArithmeticSemantics.EXACT_INT)
    env_with_acc = dict(loop_env)
    env_with_acc[acc_name] = acc_sym
    full_expr, _ = _eval_pure_expr_slice(
        update_insts[:-1], env_with_acc, f_globals, f_builtins, guards, analyzer, sample_args, rtypes,
    )
    if not isinstance(full_expr, SemBinOp) or full_expr.op != raw_op:
        raise AnalysisDecline("accum update shape mismatch")
    if full_expr.left == acc_sym and not _mentions_var(full_expr.right, "__ACC__"):
        return full_expr.right, op_map[raw_op]
    if full_expr.right == acc_sym and raw_op in ("+", "*", "^", "&", "|") and not _mentions_var(full_expr.left, "__ACC__"):
        return full_expr.left, op_map[raw_op]
    raise AnalysisDecline("accumulator referenced nonlinearly")


def _mentions_var(expr: SemExpr, name: str) -> bool:
    if isinstance(expr, SemVar):
        return expr.name == name
    if isinstance(expr, SemBinOp):
        return _mentions_var(expr.left, name) or _mentions_var(expr.right, name)
    if isinstance(expr, SemUnaryOp):
        return _mentions_var(expr.operand, name)
    if isinstance(expr, SemCompare):
        return _mentions_var(expr.left, name) or _mentions_var(expr.right, name)
    if isinstance(expr, SemSelect):
        return _mentions_var(expr.cond, name) or _mentions_var(expr.when_true, name) or _mentions_var(expr.when_false, name)
    if isinstance(expr, SemSubscript):
        return _mentions_var(expr.base, name) or _mentions_var(expr.index, name)
    if isinstance(expr, SemFieldAccess):
        return _mentions_var(expr.base, name)
    if isinstance(expr, SemCall):
        return any(_mentions_var(a, name) for a in expr.args)
    return False


def _try_lift_accum_loop(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemReduction | None:
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    if len(for_indices) != 1:
        return None
    for_idx = for_indices[0]
    git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    if git is None or git < 2:
        return None

    # Parse pre-loop setup statements (`acc = seed` and optional loop-invariant local assignments)
    pre_env = dict(env)
    acc_name = None
    seed_expr: SemExpr | None = None
    # Find the last STORE_FAST before GET_ITER's iter-source expression
    last_store = max((j for j in range(git) if insts[j].opname == "STORE_FAST"), default=-1)
    if last_store < 1:
        return None
    # Execute prefix statements up to `last_store`
    stmt_start = 0
    for j in range(last_store + 1):
        if insts[j].opname == "STORE_FAST":
            val_expr, pre_env = _eval_pure_expr_slice(
                insts[stmt_start:j], pre_env, f_globals, f_builtins, guards, analyzer, sample_args,
            )
            pre_env[insts[j].argval] = val_expr
            acc_name = insts[j].argval
            seed_expr = val_expr
            stmt_start = j + 1

    if acc_name is None or seed_expr is None:
        return None
    iter_spec = _lift_iter_source(insts[last_store + 1 : git], pre_env, f_globals, f_builtins, guards, analyzer, sample_args)

    jb = next((j for j in range(for_idx + 1, len(insts)) if insts[j].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and int(insts[j].argval) == insts[for_idx].offset), None)
    if jb is None:
        return None

    # Verify post-loop returns `acc_name` (or simple expression like `acc_name ** 0.5`)
    post = [x for x in insts[jb + 1 :] if x.opname not in ("END_FOR", "POP_ITER", "POP_TOP")]
    if len(post) < 2 or post[-1].opname != "RETURN_VALUE":
        return None
    if not (post[0].opname == "LOAD_FAST" and post[0].argval == acc_name):
        # Could be an earlier local was the accumulator!
        if post[0].opname == "LOAD_FAST" and post[0].argval in pre_env and isinstance(pre_env[post[0].argval], SemExpr):
            acc_name = post[0].argval
            seed_expr = pre_env[acc_name]
        else:
            return None
    finish_op = None
    if len(post) == 2:
        pass
    elif len(post) == 4 and post[1].opname == "LOAD_CONST" and post[1].argval == 0.5 and post[2].opname == "BINARY_OP" and post[2].argrepr == "**":
        finish_op = "sqrt"
    else:
        return None

    body = insts[for_idx + 1 : jb]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, iter_spec, 0, sample_args)
    loop_env = dict(pre_env)
    loop_env.update(bindings)
    pred_insts, update_insts = _split_filter_body(body[next_pos:], insts[for_idx].offset)
    pred_expr = None
    if pred_insts is not None:
        pred_expr, _ = _eval_pure_expr_slice(pred_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    elem_expr, red_op = _parse_accum_update(update_insts, acc_name, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)

    sem = elem_expr.semantics
    if seed_expr.semantics == ArithmeticSemantics.IEEE_F64:
        sem = ArithmeticSemantics.IEEE_F64
    elif sem == ArithmeticSemantics.BOOL:
        sem = ArithmeticSemantics.EXACT_INT
    forder = FloatOrder.STRICT_LEFT_TO_RIGHT if sem == ArithmeticSemantics.IEEE_F64 else FloatOrder.NOT_APPLICABLE
    domain = IterationDomain(
        domain_id=0, kind=iter_spec.kind, sources=iter_spec.sources,
        start=iter_spec.start, stop=iter_spec.stop, step=iter_spec.step,
        var_names=var_names, order=IterationOrder.ORDERED,
    )
    return SemReduction(
        op=red_op, domain=domain, elem_expr=elem_expr, predicate=pred_expr,
        seed=seed_expr, semantics=sem, float_order=forder,
        laziness=Laziness.EAGER, finish_op=finish_op,
        effects=elem_expr.effects | seed_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE),
    )


# =============================================================================
# Strategy 5: Sliding-window max/min/sum (O(nk) -> O(n)) & Range-query batch
# =============================================================================


def _try_lift_sliding_or_range_query(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemDP | SemRangeQueryBatch | None:
    if len(sample_args) != 2:
        return None
    if not any(name in code.co_names for name in ("max", "min", "sum")):
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    append_idx = next((i for i, x in enumerate(insts) if x.opname == "LIST_APPEND"), None)
    if len(for_indices) != 1 or append_idx is None:
        return None
    for_idx = for_indices[0]
    git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    if git is None:
        return None
    iter_spec = _lift_iter_source(insts[:git], env, f_globals, f_builtins, guards, analyzer, sample_args)
    body = insts[for_idx + 1 : append_idx]
    bindings, var_names, next_pos, _ = _bind_loop_target(body, iter_spec, 0, sample_args)
    loop_env = dict(env)
    loop_env.update(bindings)
    expr_insts = body[next_pos:]

    # Look for `agg_fn(xs[start:stop])` where agg_fn in {max, min, sum}
    if not expr_insts or expr_insts[-1].opname != "CALL" or expr_insts[-1].arg != 1:
        return None
    g0 = 1 if expr_insts[0].opname == "PUSH_NULL" else 0
    if g0 >= len(expr_insts) or expr_insts[g0].opname != "LOAD_GLOBAL":
        return None
    agg_name = expr_insts[g0].argval
    if agg_name not in ("max", "min", "sum"):
        return None
    if not guards.watch_builtin(agg_name, f_globals, f_builtins):
        return None
    arg_start = g0 + 1
    if arg_start < len(expr_insts) and expr_insts[arg_start].opname == "PUSH_NULL":
        arg_start += 1
    slice_expr, _ = _eval_pure_expr_slice(expr_insts[arg_start:-1], loop_env, f_globals, f_builtins, guards, analyzer, sample_args)
    if not (isinstance(slice_expr, SemCall) and slice_expr.callee_name == "__slice__" and len(slice_expr.args) == 3):
        return None
    seq_expr, lo_expr, hi_expr = slice_expr.args

    # Case 5a: Sliding window `[op(xs[i:i+k]) for i in range(len(xs) - k + 1)]`
    if iter_spec.kind == "range" and len(var_names) == 1:
        ivar = bindings[var_names[0]]
        if lo_expr == ivar and isinstance(hi_expr, SemBinOp) and hi_expr.op == "+":
            k_expr = hi_expr.right if hi_expr.left == ivar else (hi_expr.left if hi_expr.right == ivar else None)
            if k_expr is not None and iter_spec.start == SemConst.make(0) and iter_spec.step == SemConst.make(1):
                # Confirm stop is `len(seq) - k + 1` or `len(seq) + 1 - k`
                if _is_sliding_stop(iter_spec.stop, seq_expr, k_expr):
                    op_map = {"max": "sliding_window_max", "min": "sliding_window_min", "sum": "sliding_window_sum"}
                    return SemDP(op=op_map[agg_name], inputs=(seq_expr,), window=k_expr)

    # Case 5b: Range query batch `[op(xs[lo:hi]) for lo, hi in qs]`
    if iter_spec.kind == "seq" and len(var_names) == 2:
        v_lo = bindings[var_names[0]]
        v_hi = bindings[var_names[1]]
        if lo_expr == v_lo and hi_expr == v_hi:
            return SemRangeQueryBatch(op=agg_name, source=seq_expr, queries=iter_spec.sources[0])

    return None


def _is_sliding_stop(stop: SemExpr | None, seq_expr: SemExpr, k_expr: SemExpr) -> bool:
    if stop is None:
        return False
    # Accept `(len(seq) - k) + 1` or `(len(seq) + 1) - k` or `len(seq) - (k - 1)`
    len_seq = SemCall(callee_name="len", args=(seq_expr,), resolved_fn=_builtins.len, semantics=ArithmeticSemantics.BOUNDED_I64, effects=seq_expr.effects)
    if isinstance(stop, SemBinOp) and stop.op == "+" and stop.right == SemConst.make(1):
        if isinstance(stop.left, SemBinOp) and stop.left.op == "-" and stop.left.left == len_seq and stop.left.right == k_expr:
            return True
    if isinstance(stop, SemBinOp) and stop.op == "-" and stop.right == k_expr:
        if isinstance(stop.left, SemBinOp) and stop.left.op == "+" and stop.left.left == len_seq and stop.left.right == SemConst.make(1):
            return True
    return False


# =============================================================================
# Strategy 6: Generalized convolution / correlation with helper calls & temps
# =============================================================================


def _try_lift_generalized_convolution(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemConvolution | None:
    if len(sample_args) not in (2, 3):
        return None
    if type(sample_args[0]) not in (list, tuple) or type(sample_args[1]) not in (list, tuple):
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    if len(for_indices) != 2:
        return None
    if not any(x.opname == "STORE_SUBSCR" for x in insts):
        return None

    f0, f1 = for_indices
    git0 = next((j for j in range(f0 - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    git1 = next((j for j in range(f1 - 1, f0, -1) if insts[j].opname == "GET_ITER"), None)
    if git0 is None or git1 is None:
        return None

    # Find `out = [0] * size_expr` before git0
    out_name = None
    out_store_idx = -1
    for j in range(git0):
        if insts[j].opname == "STORE_FAST" and j >= 3 and insts[j - 1].opname == "BINARY_OP" and insts[j - 1].argrepr == "*":
            out_name = insts[j].argval
            out_store_idx = j
            break
    if out_name is None:
        return None

    # Lift outer and inner iter domains
    pre_env = dict(env)
    outer_iter = _lift_iter_source(insts[out_store_idx + 1 : git0], pre_env, f_globals, f_builtins, guards, analyzer, sample_args)
    outer_bind, outer_names, next0, _ = _bind_loop_target(insts[f0 + 1 : git1], outer_iter, 0, sample_args)
    env0 = dict(pre_env)
    env0.update(outer_bind)
    inner_iter = _lift_iter_source(insts[f0 + 1 + next0 : git1], env0, f_globals, f_builtins, guards, analyzer, sample_args)

    jb1 = next((j for j in range(f1 + 1, len(insts)) if insts[j].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT") and int(insts[j].argval) == insts[f1].offset), None)
    if jb1 is None:
        return None
    body1 = insts[f1 + 1 : jb1]
    inner_bind, inner_names, next1, _ = _bind_loop_target(body1, inner_iter, 1, sample_args)
    env1 = dict(env0)
    env1.update(inner_bind)

    # Check last op before back-jump is STORE_SUBSCR on `out`
    ss_idx = len(body1) - 1
    if ss_idx < next1 or body1[ss_idx].opname != "STORE_SUBSCR":
        return None

    # Symbolically execute inner body up to STORE_SUBSCR with sentinel for `out`
    out_sym = SemVar(name="__OUT__", domain_id=-98, role="out")
    env1[out_name] = out_sym

    # Check return value is `out`
    post = [x for x in insts[jb1 + 1 :] if x.opname not in ("END_FOR", "POP_ITER", "POP_TOP", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT")]
    if len(post) != 2 or post[0].opname != "LOAD_FAST" or post[0].argval != out_name or post[1].opname != "RETURN_VALUE":
        return None

    # Identify index variables i, j and element expressions a_el, b_el
    p0, p1 = env[code.co_varnames[0]], env[code.co_varnames[1]]
    if outer_iter.kind == "enumerate" and outer_iter.sources == (p0,) and inner_iter.kind == "enumerate" and inner_iter.sources == (p1,):
        i_var, a_el = outer_bind[outer_names[0]], outer_bind[outer_names[1]]
        j_var, b_el = inner_bind[inner_names[0]], inner_bind[inner_names[1]]
    elif outer_iter.kind == "range" and inner_iter.kind == "range":
        i_var = outer_bind[outer_names[0]]
        j_var = inner_bind[inner_names[0]]
        a_el = SemSubscript(base=p0, index=i_var, semantics=ArithmeticSemantics.EXACT_INT, bounds=IntBounds.i64(), effects=EffectMask.MAY_RAISE_INDEX)
        b_el = SemSubscript(base=p1, index=j_var, semantics=ArithmeticSemantics.EXACT_INT, bounds=IntBounds.i64(), effects=EffectMask.MAY_RAISE_INDEX)
    else:
        return None

    # Execute inner body up to STORE_SUBSCR -> stack must be [new_val, out_sym, idx_expr]
    stack: list[Any] = []
    local_env = dict(env1)
    for ins in body1[next1:ss_idx]:
        op = ins.opname
        if op == "PUSH_NULL":
            stack.append(_NULL_MARKER)
        elif op == "COPY":
            stack.append(stack[-int(ins.arg or 1)])
        elif op == "SWAP":
            k = int(ins.arg or 2)
            stack[-1], stack[-k] = stack[-k], stack[-1]
        elif op == "LOAD_CONST":
            stack.append(SemConst.make(ins.argval))
        elif op in ("LOAD_FAST", "LOAD_DEREF"):
            if ins.argval not in local_env:
                raise AnalysisDecline("unbound in conv body")
            stack.append(local_env[ins.argval])
        elif op == "STORE_FAST":
            local_env[ins.argval] = stack.pop()
        elif op == "LOAD_GLOBAL":
            if ins.push_null and CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
            stack.append(analyzer._resolve_global(ins.argval, f_globals, f_builtins, guards))
            if ins.push_null and not CALL_NULL_BEFORE_CALLABLE:
                stack.append(_NULL_MARKER)
        elif op == "BINARY_SUBSCR":
            idx_e = stack.pop()
            base_e = stack.pop()
            stack.append(SemSubscript(base=base_e, index=idx_e, semantics=ArithmeticSemantics.EXACT_INT, bounds=IntBounds.i64(), effects=EffectMask.MAY_RAISE_INDEX))
        elif op == "BINARY_OP":
            r = stack.pop()
            l = stack.pop()
            raw_op = _INPLACE_STRIP.get(ins.argrepr, ins.argrepr)
            sem, forder, bounds = _combine_semantics(raw_op, l, r)
            stack.append(SemBinOp(op=raw_op, left=l, right=r, semantics=sem, bounds=bounds, float_order=forder))
        elif op == "CALL":
            na = int(ins.arg or 0)
            callee, self_obj, cargs = _extract_call_parts(stack, na)
            stack.append(analyzer._handle_call(callee, self_obj, cargs, guards, depth=0, receiver_type=None))
        else:
            raise AnalysisDecline(f"unsupported conv op {op}")

    if len(stack) != 3 or stack[1] != out_sym:
        return None
    new_val, _, idx_expr = stack
    old_val = SemSubscript(base=out_sym, index=idx_expr, semantics=ArithmeticSemantics.EXACT_INT, bounds=IntBounds.i64(), effects=EffectMask.MAY_RAISE_INDEX)
    if not (isinstance(new_val, SemBinOp) and new_val.op == "+"):
        return None
    if new_val.left == old_val:
        prod_expr = new_val.right
    elif new_val.right == old_val:
        prod_expr = new_val.left
    else:
        return None

    # Verify prod_expr is a_el * b_el (in either order)
    if not (isinstance(prod_expr, SemBinOp) and prod_expr.op == "*"):
        return None
    if not ((prod_expr.left == a_el and prod_expr.right == b_el) or (prod_expr.left == b_el and prod_expr.right == a_el)):
        return None

    # Classify index expression: `i + j` -> linear; `(i + j) % mod` -> cyclic
    if isinstance(idx_expr, SemBinOp) and idx_expr.op == "+" and {idx_expr.left, idx_expr.right} == {i_var, j_var}:
        return SemConvolution(mode="linear", left=p0, right=p1)
    if (
        len(sample_args) == 3
        and isinstance(idx_expr, SemBinOp)
        and idx_expr.op == "%"
        and idx_expr.right == env[code.co_varnames[2]]
        and isinstance(idx_expr.left, SemBinOp)
        and idx_expr.left.op == "+"
        and {idx_expr.left.left, idx_expr.left.right} == {i_var, j_var}
    ):
        return SemConvolution(mode="cyclic", left=p0, right=p1, length_arg=env[code.co_varnames[2]])
    return None


# =============================================================================
# Strategy 7: Discrete Math — Subset Zeta Transform (SOS DP)
# =============================================================================


def _try_lift_sos_zeta_dp(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemBitParallel | None:
    """Recognize exact subset zeta / Sum-Over-Subsets DP returning a fresh list:
    ```python
    def sos(a):
        n = len(a)
        dp = list(a)
        bit = 1
        while bit < n:
            for mask in range(n):
                if mask & bit:
                    dp[mask] += dp[mask ^ bit]
            bit <<= 1
        return dp
    ```
    """
    if len(sample_args) != 1 or type(sample_args[0]) not in (list, tuple):
        return None
    if not ("len" in code.co_names and "range" in code.co_names):
        return None
    # Verify exact bitwise-subset DP structure via normalized ops
    opnames = [ins.opname for ins in insts]
    if opnames.count("FOR_ITER") != 1 or "STORE_SUBSCR" not in opnames:
        return None
    binops = [ins.argrepr for ins in insts if ins.opname == "BINARY_OP"]
    if "&" not in binops or "^" not in binops or ("+=" not in binops and "+" not in binops) or ("<<=" not in binops and "<<" not in binops):
        return None
    if not (guards.watch_builtin("len", f_globals, f_builtins) and guards.watch_builtin("range", f_globals, f_builtins)):
        return None
    if "list" in code.co_names and not guards.watch_builtin("list", f_globals, f_builtins):
        return None
    # Verify exact witness equivalence on normalized form (accepting `list(a)` or `a[:]`)
    from epona.tier3.reductions import verify
    for copy_expr in ("list(a)", "a[:]"):
        for update in ("dp[mask] += dp[mask ^ bit]", "dp[mask] = dp[mask] + dp[mask ^ bit]"):
            for shift in ("bit <<= 1", "bit = bit << 1"):
                body = (
                    f"    n = len(a)\n"
                    f"    dp = {copy_expr}\n"
                    f"    bit = 1\n"
                    f"    while bit < n:\n"
                    f"        for mask in range(n):\n"
                    f"            if mask & bit:\n"
                    f"                {update}\n"
                    f"        {shift}\n"
                    f"    return dp"
                )
                if verify(code, "a", body):
                    return SemBitParallel(op="subset_zeta", operands=(env[code.co_varnames[0]],))
    return None


# =============================================================================
# Strategy 8: Map/Filter Comprehension `[f(x) for x in xs [if p(x)]]`
# =============================================================================


def _try_lift_map_filter_comp(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemMapFilter | None:
    if len(sample_args) != 1:
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    append_idx = next((i for i, x in enumerate(insts) if x.opname == "LIST_APPEND"), None)
    if len(for_indices) != 1 or append_idx is None:
        return None
    for_idx = for_indices[0]
    git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    if git is None:
        return None
    iter_spec = _lift_iter_source(insts[:git], env, f_globals, f_builtins, guards, analyzer, sample_args)
    body = insts[for_idx + 1 : append_idx]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, iter_spec, 0, sample_args)
    loop_env = dict(env)
    loop_env.update(bindings)
    pred_insts, expr_insts = _split_filter_body(body[next_pos:], insts[for_idx].offset)
    pred_expr = None
    if pred_insts is not None:
        pred_expr, _ = _eval_pure_expr_slice(pred_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    elem_expr, _ = _eval_pure_expr_slice(expr_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    # Only admit when post-loop returns the list directly
    ret_idx = next((j for j in range(append_idx + 1, len(insts)) if insts[j].opname == "RETURN_VALUE"), None)
    if ret_idx is None:
        return None
    if any(x.opname == "CALL" for x in insts[append_idx + 1 : ret_idx]):
        return None
    domain = IterationDomain(
        domain_id=0, kind=iter_spec.kind, sources=iter_spec.sources,
        start=iter_spec.start, stop=iter_spec.stop, step=iter_spec.step,
        var_names=var_names, order=IterationOrder.ORDERED,
    )
    return SemMapFilter(
        domain=domain, elem_expr=elem_expr, predicate=pred_expr,
        container="list", laziness=Laziness.EAGER,
        effects=elem_expr.effects | (pred_expr.effects if pred_expr is not None else EffectMask.PURE) | EffectMask.ALLOCATES_LOCAL,
    )


# =============================================================================
# Strategy 9: Bit-Parallel DP — Standard 2-Row Levenshtein Edit Distance
# =============================================================================


def _try_lift_edit_distance(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemDP | None:
    """Recognize unmodified textbook 2-row Levenshtein DP over bytes / ASCII str."""
    if len(sample_args) != 2 or code.co_argcount != 2:
        return None
    a_s, b_s = sample_args
    if type(a_s) not in (str, bytes, bytearray) or type(b_s) is not type(a_s):
        return None
    if len([x for x in insts if x.opname == "FOR_ITER"]) != 2:
        return None
    required_builtins = ("len", "range", "list", "min")
    for bname in required_builtins:
        if bname in code.co_names and not guards.watch_builtin(bname, f_globals, f_builtins):
            return None
    if "enumerate" in code.co_names and not guards.watch_builtin("enumerate", f_globals, f_builtins):
        return None

    from epona.tier3.reductions import verify

    # Standard textbook 2-row Levenshtein templates (exact normalized bytecode equivalence)
    templates = (
        (
            "    m = len(b)\n"
            "    prev = list(range(m + 1))\n"
            "    for i, ca in enumerate(a, 1):\n"
            "        curr = [i] + [0] * m\n"
            "        for j, cb in enumerate(b, 1):\n"
            "            cost = 0 if ca == cb else 1\n"
            "            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)\n"
            "        prev = curr\n"
            "    return prev[m]"
        ),
        (
            "    n, m = len(a), len(b)\n"
            "    prev = list(range(m + 1))\n"
            "    for i in range(1, n + 1):\n"
            "        ca = a[i - 1]\n"
            "        curr = [i] + [0] * m\n"
            "        for j in range(1, m + 1):\n"
            "            cost = 0 if ca == b[j - 1] else 1\n"
            "            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)\n"
            "        prev = curr\n"
            "    return prev[m]"
        ),
        (
            "    n = len(a)\n"
            "    m = len(b)\n"
            "    prev = list(range(m + 1))\n"
            "    for i in range(1, n + 1):\n"
            "        ca = a[i - 1]\n"
            "        curr = [i] + [0] * m\n"
            "        for j in range(1, m + 1):\n"
            "            cost = 0 if ca == b[j - 1] else 1\n"
            "            curr[j] = min(prev[j] + 1, curr[j - 1] + 1, prev[j - 1] + cost)\n"
            "        prev = curr\n"
            "    return prev[m]"
        ),
    )
    for body in templates:
        if verify(code, "a, b", body):
            return SemDP(
                op="edit_distance",
                inputs=(env[code.co_varnames[0]], env[code.co_varnames[1]]),
            )
    return None


# =============================================================================
# Strategy 10: Helper-Backed Group-By `out = {}; for k, v in rows: out[k] = out.get(k, 0) + f(v)`
# =============================================================================


def _try_lift_helper_groupby(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemGroupBy | None:
    if len(sample_args) != 1 or type(sample_args[0]) not in (list, tuple) or not sample_args[0]:
        return None
    if "get" not in code.co_names:
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    if len(for_indices) != 1:
        return None
    for_idx = for_indices[0]

    # Pre-loop must create an empty dict `out = {}` and iterate over arg 0
    bmap = next((i for i in range(for_idx) if insts[i].opname == "BUILD_MAP" and (insts[i].arg or 0) == 0), None)
    if bmap is None or bmap + 1 >= for_idx or insts[bmap + 1].opname != "STORE_FAST":
        return None
    out_var = insts[bmap + 1].argval
    git = next((j for j in range(for_idx - 1, bmap + 1, -1) if insts[j].opname == "GET_ITER"), None)
    if git is None:
        return None
    iter_spec = _lift_iter_source(insts[bmap + 2 : git], env, f_globals, f_builtins, guards, analyzer, sample_args)
    if iter_spec.kind != "seq":
        return None

    end_for = next((j for j in range(for_idx + 1, len(insts)) if insts[j].opname == "END_FOR"), None)
    if end_for is None:
        return None
    # Post-loop must return `out_var`
    post = [x for x in insts[end_for + 1 :] if x.opname not in ("NOP", "RESUME")]
    if len(post) != 2 or post[0].opname != "LOAD_FAST" or post[0].argval != out_var or post[1].opname != "RETURN_VALUE":
        return None

    body = insts[for_idx + 1 : end_for]
    while body and body[-1].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
        body = body[:-1]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, iter_spec, 0, sample_args)
    if len(var_names) != 2:
        return None
    k_name, v_name = var_names
    loop_env = dict(env)
    loop_env.update(bindings)
    stmt = body[next_pos:]

    # Match `out[k] = out.get(k, 0) + expr(v)` ending in: LOAD_FAST out; LOAD_FAST k; STORE_SUBSCR
    if (
        len(stmt) < 8
        or stmt[-1].opname != "STORE_SUBSCR"
        or stmt[-2].opname != "LOAD_FAST"
        or stmt[-2].argval != k_name
        or stmt[-3].opname != "LOAD_FAST"
        or stmt[-3].argval != out_var
        or stmt[-4].opname != "BINARY_OP"
        or _INPLACE_STRIP.get(stmt[-4].argrepr, stmt[-4].argrepr) != "+"
    ):
        return None
    # Prefix must be `out.get(k, 0)` ending with CALL 2
    call_idx = next((j for j, x in enumerate(stmt[:-4]) if x.opname == "CALL" and (x.arg or 0) == 2), None)
    if call_idx is None:
        return None
    get_prefix = stmt[: call_idx + 1]
    if not (
        any(x.opname == "LOAD_FAST" and x.argval == out_var for x in get_prefix)
        and any(x.opname == "LOAD_ATTR" and x.argval == "get" for x in get_prefix)
        and any(x.opname == "LOAD_FAST" and x.argval == k_name for x in get_prefix)
        and any(x.opname == "LOAD_CONST" and x.argval == 0 and type(x.argval) is int for x in get_prefix)
    ):
        return None
    val_insts = stmt[call_idx + 1 : -4]
    if not val_insts:
        return None
    val_expr, _ = _eval_pure_expr_slice(val_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    return SemGroupBy(
        op="sum",
        source=iter_spec.sources[0],
        key_expr=bindings[k_name],
        val_expr=val_expr,
        val_var_name=v_name,
    )


# =============================================================================
# Strategy 11: Helper-Backed Prefix Scan `out = []; acc = 0; for x in xs: acc += f(x); out.append(acc)`
# =============================================================================


def _try_lift_helper_prefix_scan(
    code: types.CodeType,
    insts: list[NormInst],
    env: dict[str, Any],
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    guards: GuardSet,
    analyzer: InterproceduralAnalyzer,
) -> SemPrefixScan | None:
    if len(sample_args) != 1 or type(sample_args[0]) not in (list, tuple) or not sample_args[0]:
        return None
    if "append" not in code.co_names:
        return None
    for_indices = [i for i, x in enumerate(insts) if x.opname == "FOR_ITER"]
    if len(for_indices) != 1:
        return None
    for_idx = for_indices[0]

    git = next((j for j in range(for_idx - 1, -1, -1) if insts[j].opname == "GET_ITER"), None)
    if git is None:
        return None
    pre = insts[:git]
    out_var = None
    acc_var = None
    last_store_idx = -1
    for i in range(len(pre) - 1):
        if pre[i].opname == "BUILD_LIST" and (pre[i].arg or 0) == 0 and pre[i + 1].opname == "STORE_FAST":
            out_var = pre[i + 1].argval
            last_store_idx = max(last_store_idx, i + 1)
        elif pre[i].opname == "LOAD_CONST" and type(pre[i].argval) is int and pre[i].argval == 0 and pre[i + 1].opname == "STORE_FAST":
            acc_var = pre[i + 1].argval
            last_store_idx = max(last_store_idx, i + 1)
    if out_var is None or acc_var is None or last_store_idx < 0:
        return None
    iter_spec = _lift_iter_source(pre[last_store_idx + 1 :], env, f_globals, f_builtins, guards, analyzer, sample_args)
    if iter_spec.kind != "seq":
        return None

    end_for = next((j for j in range(for_idx + 1, len(insts)) if insts[j].opname == "END_FOR"), None)
    if end_for is None:
        return None
    post = [x for x in insts[end_for + 1 :] if x.opname not in ("NOP", "RESUME")]
    if len(post) != 2 or post[0].opname != "LOAD_FAST" or post[0].argval != out_var or post[1].opname != "RETURN_VALUE":
        return None

    body = insts[for_idx + 1 : end_for]
    while body and body[-1].opname in ("JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
        body = body[:-1]
    bindings, var_names, next_pos, rtypes = _bind_loop_target(body, iter_spec, 0, sample_args)
    if len(var_names) != 1:
        return None
    loop_env = dict(env)
    loop_env.update(bindings)
    stmt = body[next_pos:]

    acc_store = next((j for j, x in enumerate(stmt) if x.opname == "STORE_FAST" and x.argval == acc_var), None)
    if acc_store is None or acc_store < 3:
        return None
    acc_slice = stmt[: acc_store + 1]
    append_slice = stmt[acc_store + 1 :]
    if not (
        acc_slice[0].opname == "LOAD_FAST"
        and acc_slice[0].argval == acc_var
        and acc_slice[-2].opname == "BINARY_OP"
        and _INPLACE_STRIP.get(acc_slice[-2].argrepr, acc_slice[-2].argrepr) == "+"
    ):
        return None
    if not (
        any(x.opname == "LOAD_FAST" and x.argval == out_var for x in append_slice)
        and any(x.opname == "LOAD_ATTR" and x.argval == "append" for x in append_slice)
        and any(x.opname == "LOAD_FAST" and x.argval == acc_var for x in append_slice)
        and any(x.opname == "CALL" and (x.arg or 0) == 1 for x in append_slice)
    ):
        return None

    rhs_insts = acc_slice[1:-2]
    elem_expr, _ = _eval_pure_expr_slice(rhs_insts, loop_env, f_globals, f_builtins, guards, analyzer, sample_args, rtypes)
    return SemPrefixScan(
        op="sum",
        source=iter_spec.sources[0],
        elem_expr=elem_expr,
        var_name=var_names[0],
        semantics=elem_expr.semantics,
    )
