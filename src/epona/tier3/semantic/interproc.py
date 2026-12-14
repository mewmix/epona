"""Interprocedural call-graph analysis, effect summaries, and guarded inlining.

Never assumes a Python function is pure merely because it looks simple: every
instruction, global binding, closure cell, default value, and class MRO entry
is verified and recorded in `GuardSet`. Speculative operations that could
duplicate observable side effects on fallback are strictly forbidden.
"""

from __future__ import annotations

import builtins as _builtins
import math as _math
import types
from typing import Any

from epona.tier3.bytecode_frontend import CALL_NULL_BEFORE_CALLABLE, NormInst, normalize_bytecode
from epona.tier3.semantic.ir import (
    AliasKind,
    ArithmeticSemantics,
    EffectMask,
    EffectSummary,
    FloatOrder,
    GuardSet,
    IdentityContract,
    IntBounds,
    SemBinOp,
    SemCall,
    SemCompare,
    SemConst,
    SemExpr,
    SemFieldAccess,
    SemParam,
    SemSelect,
    SemSubscript,
    SemUnaryOp,
    SemanticBudget,
)

_MISSING = object()

_PURE_MATH_UNARY = frozenset((
    "sqrt", "fabs", "floor", "ceil", "sin", "cos", "tan",
    "asin", "acos", "atan", "exp", "log", "log2", "log10",
    "radians", "degrees",
))
_PURE_MATH_BINARY = frozenset(("atan2", "hypot"))
_PURE_BUILTINS = frozenset(("abs", "min", "max", "len", "int", "float", "bool"))

_BINARY_ARITH_OPS = frozenset(("+", "-", "*", "/", "//", "%", "**", "&", "|", "^", "<<", ">>"))
_MAY_RAISE_ARITH_OPS = frozenset(("/", "//", "%", "**", "<<", ">>"))

_INPLACE_STRIP = {
    "+=": "+", "-=": "-", "*=": "*", "/=": "/", "//=": "//", "%=": "%",
    "**=": "**", "&=": "&", "|=": "|", "^=": "^", "<<=": "<<", ">>=": ">>",
}


class AnalysisDecline(Exception):
    """Raised when an instruction or callee cannot be proven safe within budget."""


def _combine_semantics(op: str, left: SemExpr, right: SemExpr) -> tuple[ArithmeticSemantics, FloatOrder, IntBounds]:
    ls, rs = left.semantics, right.semantics
    if op == "/":
        return ArithmeticSemantics.IEEE_F64, FloatOrder.STRICT_LEFT_TO_RIGHT, IntBounds.unbounded()
    if ls == ArithmeticSemantics.IEEE_F64 or rs == ArithmeticSemantics.IEEE_F64:
        return ArithmeticSemantics.IEEE_F64, FloatOrder.STRICT_LEFT_TO_RIGHT, IntBounds.unbounded()
    if ls == ArithmeticSemantics.EXACT_RATIONAL or rs == ArithmeticSemantics.EXACT_RATIONAL:
        if op in ("+", "-", "*", "/"):
            return ArithmeticSemantics.EXACT_RATIONAL, FloatOrder.NOT_APPLICABLE, IntBounds.unbounded()
        return ArithmeticSemantics.UNKNOWN, FloatOrder.NOT_APPLICABLE, IntBounds.unbounded()
    if ls in (ArithmeticSemantics.BOUNDED_I64, ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOOL) and rs in (
        ArithmeticSemantics.BOUNDED_I64, ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOOL
    ):
        b = _infer_binop_bounds(op, left.bounds, right.bounds)
        if op == "%":
            if isinstance(right, SemConst) and type(right.value) is int and right.value > 0:
                return ArithmeticSemantics.MODULAR_INT, FloatOrder.NOT_APPLICABLE, IntBounds(0, right.value - 1)
        if b.fits_i64():
            return ArithmeticSemantics.BOUNDED_I64, FloatOrder.NOT_APPLICABLE, b
        return ArithmeticSemantics.EXACT_INT, FloatOrder.NOT_APPLICABLE, b
    return ArithmeticSemantics.UNKNOWN, FloatOrder.NOT_APPLICABLE, IntBounds.unbounded()


def _infer_binop_bounds(op: str, lb: IntBounds, rb: IntBounds) -> IntBounds:
    if op == "+":
        return lb.add(rb)
    if op == "-":
        return lb.sub(rb)
    if op == "*":
        return lb.mul(rb)
    if op == "**" and rb.lo is not None and rb.lo == rb.hi and 0 <= rb.lo <= 3:
        if rb.lo == 0:
            return IntBounds.exact(1)
        cur = lb
        for _ in range(rb.lo - 1):
            cur = cur.mul(lb)
        return cur
    return IntBounds.unbounded()


def _extract_call_parts(stack: list[Any], nargs: int) -> tuple[Any, Any, tuple[Any, ...]]:
    """Pop callable, optional self/receiver, and positional args across CPython 3.11-3.15."""
    if len(stack) < nargs + 1:
        raise AnalysisDecline("stack underflow at CALL")
    args = tuple(stack[len(stack) - nargs:]) if nargs else ()
    del stack[len(stack) - nargs:]

    if len(stack) >= 2:
        top = stack[-1]
        prev = stack[-2]
        if CALL_NULL_BEFORE_CALLABLE:
            # 3.11-3.12: [NULL, callable] or [unbound_method, self]
            if prev is _NULL_MARKER:
                stack.pop()
                stack.pop()
                return top, None, args
            if isinstance(prev, _MethodRef):
                self_obj = stack.pop()
                mref = stack.pop()
                return mref, self_obj, args
        else:
            # 3.13+: [callable, NULL] or [unbound_method, self]
            if top is _NULL_MARKER:
                stack.pop()
                callee = stack.pop()
                return callee, None, args
            if isinstance(prev, _MethodRef):
                self_obj = stack.pop()
                mref = stack.pop()
                return mref, self_obj, args
    callee = stack.pop()
    return callee, None, args


class _NullSentinel:
    __slots__ = ()


_NULL_MARKER = _NullSentinel()


class _GlobalRef:
    __slots__ = ("name", "value", "owner_dict")

    def __init__(self, name: str, value: Any, owner_dict: dict[str, Any]) -> None:
        self.name = name
        self.value = value
        self.owner_dict = owner_dict


class _ModuleAttrRef:
    __slots__ = ("mod_name", "attr_name", "value", "owner_dict")

    def __init__(self, mod_name: str, attr_name: str, value: Any, owner_dict: dict[str, Any]) -> None:
        self.mod_name = mod_name
        self.attr_name = attr_name
        self.value = value
        self.owner_dict = owner_dict


class _MethodRef:
    __slots__ = ("attr_name",)

    def __init__(self, attr_name: str) -> None:
        self.attr_name = attr_name


class InterproceduralAnalyzer:
    """Builds bounded guarded effect summaries and inlines pure Python helpers & methods."""

    def __init__(self, budget: SemanticBudget | None = None) -> None:
        self.budget = budget or SemanticBudget()
        self._summary_cache: dict[tuple[int, int, tuple[Any, ...]], EffectSummary] = {}
        self._active_codes: set[int] = set()
        self._inline_count: int = 0
        self.inlined_names: list[str] = []

    def reset_budget(self) -> None:
        self._inline_count = 0
        self.inlined_names.clear()
        self._active_codes.clear()

    def resolve_and_inline_call(
        self,
        fn: types.FunctionType,
        arg_exprs: tuple[SemExpr, ...],
        guards: GuardSet,
        *,
        depth: int = 0,
        receiver_type: type | None = None,
    ) -> SemExpr | None:
        """Analyze `fn`, verify purity & guards, bind `arg_exprs`, and return inlined `SemExpr`."""
        if type(fn) is not types.FunctionType:
            return None
        code = fn.__code__
        if (
            depth >= self.budget.max_inline_depth
            or self._inline_count >= self.budget.max_inline_calls
            or id(code) in self._active_codes
            or len(code.co_code) > self.budget.max_inline_bytecode
            or code.co_flags & (0x04 | 0x08 | 0x20 | 0x80 | 0x100 | 0x200)
            or code.co_kwonlyargcount != 0
            or code.co_cellvars
            or code.co_exceptiontable
        ):
            return None

        # Resolve positional arguments + guarded default parameter values.
        nparams = code.co_argcount
        defaults = fn.__defaults__ or ()
        min_args = nparams - len(defaults)
        if not (min_args <= len(arg_exprs) <= nparams):
            return None
        bound_args: list[SemExpr] = list(arg_exprs)
        if len(bound_args) < nparams:
            missing = nparams - len(bound_args)
            default_slice = defaults[len(defaults) - missing:]
            for dv in default_slice:
                if type(dv) not in (int, float, bool, str, bytes, type(None)):
                    return None
                bound_args.append(SemConst.make(dv))

        # Guard function identity, code, globals, defaults, kwdefaults, and closure cells.
        local_guards = GuardSet()
        local_guards.watch_function(fn)

        # Build closure variable bindings (read-only immutable scalar/function/const values).
        closure_env: dict[str, Any] = {}
        if code.co_freevars:
            if not fn.__closure__ or len(fn.__closure__) != len(code.co_freevars):
                return None
            for fname, cell in zip(code.co_freevars, fn.__closure__):
                try:
                    cval = cell.cell_contents
                except ValueError:
                    return None
                local_guards.watch_cell(cell, cval)
                if type(cval) in (int, float, bool):
                    closure_env[fname] = SemConst.make(cval)
                elif type(cval) is types.FunctionType:
                    closure_env[fname] = _GlobalRef(fname, cval, {})
                elif cval is _math:
                    closure_env[fname] = _GlobalRef(fname, cval, {})
                else:
                    return None

        self._active_codes.add(id(code))
        try:
            expr, eff = self._lift_helper_body(
                code,
                tuple(bound_args),
                fn.__globals__,
                fn.__builtins__ if isinstance(fn.__builtins__, dict) else _builtins.__dict__,
                closure_env,
                local_guards,
                depth=depth,
                receiver_type=receiver_type,
            )
        except AnalysisDecline:
            return None
        finally:
            self._active_codes.discard(id(code))

        if not eff.is_side_effect_free:
            return None

        guards.merge(local_guards)
        self._inline_count += 1
        qname = getattr(code, "co_qualname", code.co_name)
        if qname not in self.inlined_names:
            self.inlined_names.append(qname)
        return expr

    def summarize_function(self, fn: types.FunctionType) -> EffectSummary:
        """Compute a conservative interprocedural EffectSummary for a function."""
        code = fn.__code__
        if (
            code.co_flags & (0x04 | 0x08 | 0x20 | 0x80 | 0x100 | 0x200)
            or code.co_kwonlyargcount != 0
            or code.co_cellvars
            or code.co_exceptiontable
            or len(code.co_code) > self.budget.max_inline_bytecode
        ):
            return EffectSummary(code=code, effects=EffectMask.UNKNOWN)
        params = tuple(
            SemParam(i, code.co_varnames[i], semantics=ArithmeticSemantics.EXACT_INT)
            for i in range(code.co_argcount)
        )
        g = GuardSet()
        expr = self.resolve_and_inline_call(fn, params, g, depth=0)
        if expr is None:
            return EffectSummary(code=code, effects=EffectMask.UNKNOWN)
        return EffectSummary(
            code=code,
            effects=expr.effects,
            return_semantics=expr.semantics,
            return_bounds=expr.bounds,
            identity=expr.identity,
            alias_kind=AliasKind.READONLY_PARAM,
            is_inlineable=True,
            body_expr=expr,
            param_names=tuple(code.co_varnames[:code.co_argcount]),
            guards=g,
            callees=tuple(self.inlined_names),
        )

    def resolve_stable_method(
        self,
        receiver_type: type,
        attr_name: str,
        guards: GuardSet,
    ) -> types.FunctionType | None:
        """Resolve a pure Python method on `receiver_type` via MRO __dict__, guarding class mutation."""
        if not isinstance(receiver_type, type):
            return None
        # Reject types with custom __getattribute__ or __getattr__ that could intercept attribute reads.
        for base in receiver_type.__mro__:
            d = base.__dict__
            if base is not object and ("__getattribute__" in d or "__getattr__" in d):
                return None
        for base in receiver_type.__mro__:
            d = base.__dict__
            if attr_name in d:
                raw = d[attr_name]
                if type(raw) is types.FunctionType:
                    guards.watch_class_method(receiver_type, attr_name, raw)
                    return raw
                return None
        return None

    def _lift_helper_body(
        self,
        code: types.CodeType,
        bound_args: tuple[SemExpr, ...],
        f_globals: dict[str, Any],
        f_builtins: dict[str, Any],
        closure_env: dict[str, Any],
        guards: GuardSet,
        *,
        depth: int,
        receiver_type: type | None,
    ) -> tuple[SemExpr, EffectMask]:
        """Symbolically execute straight-line or diamond-conditional pure helper bytecode."""
        insts = [ins for ins in normalize_bytecode(code) if ins.opname != "NOP"]
        if not insts or len(insts) > 96:
            raise AnalysisDecline("empty or oversized helper body")
        # Map offset -> instruction index for forward conditional branches.
        off_to_idx: dict[int, int] = {}
        for idx, ins in enumerate(insts):
            if ins.offset >= 0 and ins.offset not in off_to_idx:
                off_to_idx[ins.offset] = idx
        env: dict[str, Any] = {}
        for i, expr in enumerate(bound_args):
            env[code.co_varnames[i]] = expr
        return self._eval_region(
            insts, 0, env, [], f_globals, f_builtins, closure_env, guards,
            off_to_idx=off_to_idx, depth=depth, receiver_type=receiver_type, branch_depth=0,
        )

    def _eval_region(
        self,
        insts: list[NormInst],
        start_idx: int,
        env: dict[str, Any],
        stack: list[Any],
        f_globals: dict[str, Any],
        f_builtins: dict[str, Any],
        closure_env: dict[str, Any],
        guards: GuardSet,
        *,
        off_to_idx: dict[int, int],
        depth: int,
        receiver_type: type | None,
        branch_depth: int,
    ) -> tuple[SemExpr, EffectMask]:
        idx = start_idx
        eff = EffectMask.PURE
        steps = 0
        while idx < len(insts):
            steps += 1
            if steps > 128:
                raise AnalysisDecline("helper evaluation step budget exceeded")
            ins = insts[idx]
            op = ins.opname
            idx += 1

            if op == "PUSH_NULL":
                stack.append(_NULL_MARKER)
            elif op == "POP_TOP":
                if not stack:
                    raise AnalysisDecline("POP_TOP underflow")
                popped = stack.pop()
                if isinstance(popped, SemExpr) and not popped.effects.is_side_effect_free:
                    raise AnalysisDecline("discarded impure value")
            elif op == "COPY":
                k = int(ins.arg or 1)
                if k <= 0 or k > len(stack):
                    raise AnalysisDecline("COPY bounds")
                stack.append(stack[-k])
            elif op == "SWAP":
                k = int(ins.arg or 2)
                if k <= 0 or k > len(stack):
                    raise AnalysisDecline("SWAP bounds")
                stack[-1], stack[-k] = stack[-k], stack[-1]
            elif op == "LOAD_CONST":
                v = ins.argval
                if type(v) not in (int, float, bool, str, bytes, type(None)):
                    raise AnalysisDecline(f"unsupported const type {type(v)}")
                stack.append(SemConst.make(v))
            elif op == "LOAD_FAST":
                name = ins.argval
                if name not in env:
                    raise AnalysisDecline(f"unbound local {name}")
                stack.append(env[name])
            elif op == "STORE_FAST":
                if not stack:
                    raise AnalysisDecline("STORE_FAST underflow")
                val = stack.pop()
                if not isinstance(val, SemExpr):
                    raise AnalysisDecline("non-expr stored to local")
                # Preserve potential arithmetic/index exceptions even if local is dead later.
                eff |= val.effects
                env[ins.argval] = val
            elif op == "LOAD_DEREF":
                name = ins.argval
                if name not in closure_env:
                    raise AnalysisDecline(f"unsupported freevar {name}")
                eff |= EffectMask.READS_CLOSURE
                stack.append(closure_env[name])
            elif op == "LOAD_GLOBAL":
                gname = ins.argval
                eff |= EffectMask.READS_GLOBAL
                if ins.push_null and CALL_NULL_BEFORE_CALLABLE:
                    stack.append(_NULL_MARKER)
                ref = self._resolve_global(gname, f_globals, f_builtins, guards)
                stack.append(ref)
                if ins.push_null and not CALL_NULL_BEFORE_CALLABLE:
                    stack.append(_NULL_MARKER)
            elif op == "LOAD_ATTR":
                if not stack:
                    raise AnalysisDecline("LOAD_ATTR underflow")
                obj = stack.pop()
                attr = ins.argval
                if isinstance(obj, _GlobalRef) and obj.value is _math:
                    mval = getattr(_math, attr, _MISSING)
                    if mval is _MISSING:
                        raise AnalysisDecline(f"missing math.{attr}")
                    guards.watch_global(vars(_math), attr, mval)
                    if ins.push_null:
                        ref = _ModuleAttrRef("math", attr, mval, vars(_math))
                        if CALL_NULL_BEFORE_CALLABLE:
                            stack.append(_NULL_MARKER)
                            stack.append(ref)
                        else:
                            stack.append(ref)
                            stack.append(_NULL_MARKER)
                    elif type(mval) in (int, float):
                        stack.append(SemConst.make(mval))
                    else:
                        raise AnalysisDecline(f"unsupported math.{attr}")
                elif isinstance(obj, SemExpr) and not ins.push_null:
                    eff |= EffectMask.MAY_RAISE_INDEX
                    stack.append(
                        SemFieldAccess(
                            base=obj,
                            path=(attr,),
                            is_attr=True,
                            receiver_type=receiver_type if isinstance(obj, SemParam) and obj.index == 0 else None,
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
                if not (isinstance(base, SemExpr) and isinstance(index, SemExpr)):
                    raise AnalysisDecline("non-expr subscript")
                eff |= EffectMask.MAY_RAISE_INDEX
                if isinstance(index, SemConst) and type(index.value) in (str, int):
                    if isinstance(base, SemFieldAccess) and not base.is_attr and len(base.path) < 3:
                        stack.append(
                            SemFieldAccess(
                                base=base.base,
                                path=base.path + (index.value,),
                                is_attr=False,
                                effects=base.effects | EffectMask.MAY_RAISE_INDEX,
                            )
                        )
                    else:
                        stack.append(
                            SemSubscript(
                                base=base,
                                index=index,
                                effects=base.effects | index.effects | EffectMask.MAY_RAISE_INDEX,
                            )
                        )
                else:
                    stack.append(
                        SemSubscript(
                            base=base,
                            index=index,
                            effects=base.effects | index.effects | EffectMask.MAY_RAISE_INDEX,
                        )
                    )
            elif op == "BINARY_OP":
                if len(stack) < 2:
                    raise AnalysisDecline("BINARY_OP underflow")
                right = stack.pop()
                left = stack.pop()
                if not (isinstance(left, SemExpr) and isinstance(right, SemExpr)):
                    raise AnalysisDecline("non-expr binary operand")
                raw_op = _INPLACE_STRIP.get(ins.argrepr, ins.argrepr)
                if raw_op not in _BINARY_ARITH_OPS:
                    raise AnalysisDecline(f"unsupported binary op {raw_op}")
                sem, forder, bounds = _combine_semantics(raw_op, left, right)
                op_eff = left.effects | right.effects
                if raw_op in _MAY_RAISE_ARITH_OPS:
                    op_eff |= EffectMask.MAY_RAISE_ARITH
                eff |= op_eff
                stack.append(
                    SemBinOp(
                        op=raw_op,
                        left=left,
                        right=right,
                        semantics=sem,
                        bounds=bounds,
                        effects=op_eff,
                        float_order=forder,
                        modulus=int(right.value) if (raw_op == "%" and sem == ArithmeticSemantics.MODULAR_INT and isinstance(right, SemConst)) else None,
                    )
                )
            elif op in ("UNARY_NEGATIVE", "UNARY_POSITIVE", "UNARY_INVERT", "UNARY_NOT"):
                if not stack or not isinstance(stack[-1], SemExpr):
                    raise AnalysisDecline(f"{op} operand")
                x = stack.pop()
                uop = {"UNARY_NEGATIVE": "neg", "UNARY_POSITIVE": "pos", "UNARY_INVERT": "invert", "UNARY_NOT": "not"}[op]
                if uop == "not":
                    sem, b = ArithmeticSemantics.BOOL, IntBounds(0, 1)
                elif uop == "neg":
                    sem, b = x.semantics, x.bounds.neg()
                else:
                    sem, b = x.semantics, x.bounds
                stack.append(SemUnaryOp(op=uop, operand=x, semantics=sem, bounds=b, effects=x.effects))
            elif op == "TO_BOOL":
                if not stack or not isinstance(stack[-1], SemExpr):
                    raise AnalysisDecline("TO_BOOL operand")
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
                cmp_op = ins.argval if isinstance(ins.argval, str) else ins.argrepr
                cmp_op = str(cmp_op).strip()
                if cmp_op.startswith("bool(") and cmp_op.endswith(")"):
                    cmp_op = cmp_op[5:-1]
                if cmp_op not in ("<", "<=", "==", "!=", ">", ">="):
                    raise AnalysisDecline(f"unsupported compare {cmp_op}")
                op_eff = left.effects | right.effects
                eff |= op_eff
                stack.append(SemCompare(op=cmp_op, left=left, right=right, effects=op_eff))
            elif op == "IS_OP":
                if len(stack) < 2:
                    raise AnalysisDecline("IS_OP underflow")
                right = stack.pop()
                left = stack.pop()
                if not (isinstance(left, SemExpr) and isinstance(right, SemExpr)):
                    raise AnalysisDecline("non-expr is_op")
                cmp_op = "is not" if ins.arg else "is"
                stack.append(SemCompare(op=cmp_op, left=left, right=right, effects=left.effects | right.effects))
            elif op == "CALL":
                nargs = int(ins.arg or 0)
                callee, self_obj, call_args = _extract_call_parts(stack, nargs)
                if not all(isinstance(a, SemExpr) for a in call_args):
                    raise AnalysisDecline("non-expr call arg")
                res = self._handle_call(callee, self_obj, call_args, guards, depth=depth, receiver_type=receiver_type)
                eff |= res.effects
                stack.append(res)
            elif op == "JUMP_FORWARD":
                tgt = off_to_idx.get(int(ins.argval))
                if tgt is None or tgt < idx:
                    raise AnalysisDecline("non-forward jump in helper")
                idx = tgt
            elif op in ("POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE"):
                if branch_depth >= 3 or not stack or not isinstance(stack[-1], SemExpr):
                    raise AnalysisDecline("conditional branch budget exceeded")
                cond = stack.pop()
                tgt = off_to_idx.get(int(ins.argval))
                if tgt is None or tgt < idx:
                    raise AnalysisDecline("backward branch (loop) inside pure helper")
                if op == "POP_JUMP_IF_NONE":
                    cond = SemCompare(op="is", left=cond, right=SemConst.make(None), effects=cond.effects)
                    jump_on_true = True
                elif op == "POP_JUMP_IF_NOT_NONE":
                    cond = SemCompare(op="is not", left=cond, right=SemConst.make(None), effects=cond.effects)
                    jump_on_true = True
                else:
                    jump_on_true = op == "POP_JUMP_IF_TRUE"

                fall_expr, fall_eff = self._eval_region(
                    insts, idx, dict(env), list(stack), f_globals, f_builtins, closure_env, guards,
                    off_to_idx=off_to_idx, depth=depth, receiver_type=receiver_type, branch_depth=branch_depth + 1,
                )
                jump_expr, jump_eff = self._eval_region(
                    insts, tgt, dict(env), list(stack), f_globals, f_builtins, closure_env, guards,
                    off_to_idx=off_to_idx, depth=depth, receiver_type=receiver_type, branch_depth=branch_depth + 1,
                )
                # Ensure neither branch has external side effects (no speculative side effect duplication).
                if not (fall_eff.is_side_effect_free and jump_eff.is_side_effect_free):
                    raise AnalysisDecline("impure branch in helper")
                when_true, when_false = (jump_expr, fall_expr) if jump_on_true else (fall_expr, jump_expr)
                sem = when_true.semantics if when_true.semantics == when_false.semantics else ArithmeticSemantics.UNKNOWN
                if {when_true.semantics, when_false.semantics} <= {ArithmeticSemantics.BOUNDED_I64, ArithmeticSemantics.EXACT_INT}:
                    b = when_true.bounds.join(when_false.bounds)
                    sem = ArithmeticSemantics.BOUNDED_I64 if b.fits_i64() else ArithmeticSemantics.EXACT_INT
                else:
                    b = when_true.bounds.join(when_false.bounds)
                total_eff = eff | cond.effects | fall_eff | jump_eff
                return (
                    SemSelect(
                        cond=cond,
                        when_true=when_true,
                        when_false=when_false,
                        semantics=sem,
                        bounds=b,
                        effects=total_eff,
                    ),
                    total_eff,
                )
            elif op == "RETURN_VALUE":
                if len(stack) != 1 or not isinstance(stack[0], SemExpr):
                    raise AnalysisDecline("invalid return value")
                ret = stack[0]
                return ret, eff | ret.effects
            elif op == "RETURN_CONST":
                v = ins.argval
                if type(v) not in (int, float, bool, str, bytes, type(None)):
                    raise AnalysisDecline(f"unsupported RETURN_CONST {type(v)}")
                return SemConst.make(v), eff
            else:
                raise AnalysisDecline(f"unsupported helper opcode {op}")
        raise AnalysisDecline("fell off helper without return")

    def _resolve_global(
        self,
        name: str,
        f_globals: dict[str, Any],
        f_builtins: dict[str, Any],
        guards: GuardSet,
    ) -> Any:
        if name in f_globals:
            val = f_globals[name]
            if name in _PURE_BUILTINS and not _is_pure_builtin_obj(name, val):
                raise AnalysisDecline(f"shadowed builtin {name}")
            guards.watch_global(f_globals, name, val)
            if type(val) in (int, float, bool):
                return SemConst.make(val)
            if type(val) is types.FunctionType or isinstance(val, type) or val is _math or _is_pure_builtin_obj(name, val):
                return _GlobalRef(name, val, f_globals)
            raise AnalysisDecline(f"unsupported global value for {name}")
        val = f_builtins.get(name, _MISSING)
        if val is _MISSING:
            raise AnalysisDecline(f"missing global {name}")
        if _is_pure_builtin_obj(name, val):
            guards.watch_global_absent(f_globals, name)
            guards.watch_global(f_builtins, name, val)
            guards.builtin_names.add(name)
            return _GlobalRef(name, val, f_builtins)
        raise AnalysisDecline(f"unsupported builtin {name}")

    def _handle_call(
        self,
        callee: Any,
        self_obj: Any,
        args: tuple[SemExpr, ...],
        guards: GuardSet,
        *,
        depth: int,
        receiver_type: type | None,
    ) -> SemExpr:
        if isinstance(callee, _GlobalRef):
            val = callee.value
            if type(val) is types.FunctionType:
                inlined = self.resolve_and_inline_call(val, args, guards, depth=depth + 1)
                if inlined is None:
                    raise AnalysisDecline(f"callee {callee.name} not inlineable")
                return inlined
            if callee.name == "abs" and len(args) == 1 and val is _builtins.abs:
                x = args[0]
                return SemUnaryOp(op="abs", operand=x, semantics=x.semantics, effects=x.effects)
            if callee.name in ("min", "max") and len(args) == 2 and val is getattr(_builtins, callee.name):
                a, b = args
                sem = a.semantics if a.semantics == b.semantics else ArithmeticSemantics.UNKNOWN
                return SemCall(callee_name=callee.name, args=args, resolved_fn=val, semantics=sem, effects=a.effects | b.effects)
            if callee.name in ("int", "float", "bool", "len") and len(args) == 1 and val is getattr(_builtins, callee.name):
                sem = {"int": ArithmeticSemantics.EXACT_INT, "float": ArithmeticSemantics.IEEE_F64,
                       "bool": ArithmeticSemantics.BOOL, "len": ArithmeticSemantics.BOUNDED_I64}[callee.name]
                return SemCall(callee_name=callee.name, args=args, resolved_fn=val, semantics=sem, effects=args[0].effects)
            raise AnalysisDecline(f"unsupported global call {callee.name}")

        if isinstance(callee, _ModuleAttrRef) and callee.mod_name == "math":
            if callee.attr_name in _PURE_MATH_UNARY and len(args) == 1:
                return SemUnaryOp(
                    op=f"math_{callee.attr_name}",
                    operand=args[0],
                    semantics=ArithmeticSemantics.IEEE_F64,
                    effects=args[0].effects | EffectMask.MAY_RAISE_ARITH,
                )
            if callee.attr_name in _PURE_MATH_BINARY and len(args) == 2:
                return SemCall(
                    callee_name=f"math.{callee.attr_name}",
                    args=args,
                    resolved_fn=callee.value,
                    semantics=ArithmeticSemantics.IEEE_F64,
                    effects=args[0].effects | args[1].effects | EffectMask.MAY_RAISE_ARITH,
                )
            raise AnalysisDecline(f"unsupported math call {callee.attr_name}")

        if isinstance(callee, _MethodRef) and isinstance(self_obj, SemExpr):
            rtype = receiver_type if isinstance(self_obj, SemParam) else None
            if rtype is not None:
                mfn = self.resolve_stable_method(rtype, callee.attr_name, guards)
                if mfn is not None:
                    guards.watch_instance_method(self_obj.index, rtype, callee.attr_name)
                    inlined = self.resolve_and_inline_call(
                        mfn, (self_obj,) + args, guards, depth=depth + 1, receiver_type=rtype,
                    )
                    if inlined is not None:
                        return inlined
            raise AnalysisDecline(f"unresolved method call .{callee.attr_name}")

        raise AnalysisDecline("unsupported call target")


def _is_pure_builtin_obj(name: str, val: Any) -> bool:
    return name in _PURE_BUILTINS and val is getattr(_builtins, name, _MISSING)
