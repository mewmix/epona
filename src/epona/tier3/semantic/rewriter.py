"""Bounded algebraic rewriting and canonicalization over the Guarded Semantic IR.

Preserves strict separation among:
  - Arbitrary-precision Python integers (`EXACT_INT`)
  - Overflow-checked signed 64-bit integers (`BOUNDED_I64`)
  - IEEE-754 floating-point values (`IEEE_F64`, NO unrestricted reassociation)
  - Exact rational arithmetic (`EXACT_RATIONAL`)
  - Modular integer arithmetic (`MODULAR_INT`)

Every rewrite rule documents its applicability, required guards, semantic
equivalence, expected cost delta, and fallback behavior, and runs under a hard
iteration and graph-size budget (`SemanticBudget`).
"""

from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Any

from epona.tier3.semantic.ir import (
    ArithmeticSemantics,
    EffectMask,
    FloatOrder,
    IntBounds,
    IterationDomain,
    SemBinOp,
    SemBody,
    SemCall,
    SemCompare,
    SemConst,
    SemExpr,
    SemFieldAccess,
    SemMapFilter,
    SemNestedBatch,
    SemParam,
    SemPoly,
    SemReduction,
    SemSelect,
    SemSubscript,
    SemUnaryOp,
    SemVar,
    SemanticBudget,
    SemanticFunction,
)

_EXACT_INT_DOMAINS = frozenset((ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOUNDED_I64))
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class RewriteRuleSpec:
    """Declarative specification for each bounded semantic rewrite rule."""

    name: str
    applicability: str
    required_guards: str
    equivalence: str
    cost_delta: str
    fallback: str


REWRITE_CATALOG: tuple[RewriteRuleSpec, ...] = (
    RewriteRuleSpec(
        name="const_fold_exact",
        applicability="Pure SemBinOp/SemUnaryOp on exact int/bool/rational SemConst operands",
        required_guards="None (compile-time constants)",
        equivalence="Exact Python integer/rational evaluation; div/mod by 0 never folded",
        cost_delta="-1 op per iteration",
        fallback="Keep original expression if zero divisor or >256-bit constant",
    ),
    RewriteRuleSpec(
        name="const_fold_f64_safe",
        applicability="Pure IEEE_F64 SemBinOp on finite non-zero float constants",
        required_guards="None",
        equivalence="Exact IEEE-754 evaluation preserving signed zero, NaN, and division errors",
        cost_delta="-1 float op per iteration",
        fallback="Keep original expression if non-finite or zero operand",
    ),
    RewriteRuleSpec(
        name="int_identity_simplify",
        applicability="EXACT_INT or BOUNDED_I64 pure operands (never IEEE_F64)",
        required_guards="Exact int operand types (reject bool subclasses when identity matters)",
        equivalence="x+0=x, x-0=x, x*1=x, x*0=0, x-x=0, x**0=1, x**1=x, --x=x",
        cost_delta="-1..2 ops per iteration",
        fallback="Decline if operand has potential side effects or unknown type",
    ),
    RewriteRuleSpec(
        name="f64_pow2_strength_reduce",
        applicability="IEEE_F64 SemBinOp(**, x, 2)",
        required_guards="Exact float operand type",
        equivalence="IEEE-754 pow(x, 2.0) == x * x (bit-exact including NaN, +-inf, +-0.0)",
        cost_delta="Replaces libm pow() (~15 ns) with single fmul (~1 ns)",
        fallback="Deopt on non-float operand",
    ),
    RewriteRuleSpec(
        name="poly_normalize",
        applicability="EXACT_INT / BOUNDED_I64 ring expressions (+, -, *, neg, small int ** 0..3) over bounded variables",
        required_guards="Exact int inputs & checked i64/i256 bounds at native kernel boundary",
        equivalence="Exact Z[x1,...,xk] ring identity (associativity, commutativity, distributivity)",
        cost_delta="Enables O(1) Faulhaber range sum or O(n+m) MomentIR projection",
        fallback="Deopt to CPython bigint on overflow or non-exact int",
    ),
    RewriteRuleSpec(
        name="predicate_simplify_exact",
        applicability="EXACT_INT / BOUNDED_I64 comparisons (never IEEE_F64 due to NaN)",
        required_guards="Exact int operand types",
        equivalence="not(a < b) <=> a >= b; affine shift (v - c < q) <=> v - q < c",
        cost_delta="Unlocks piecewise MomentIR cuts and range domain restriction",
        fallback="Preserve original predicate on float/unknown semantics",
    ),
    RewriteRuleSpec(
        name="cse_dedup",
        applicability="Pure side-effect-free repeated subexpressions within a single body",
        required_guards="Purity proved by EffectMask.is_pure_arithmetic",
        equivalence="DAG sharing of identical pure expressions preserves exact value & order",
        cost_delta="Eliminates redundant arithmetic evaluations",
        fallback="Never deduplicates impure or potentially-raising expressions across branches",
    ),
    RewriteRuleSpec(
        name="map_filter_fusion",
        applicability="Reduction consuming an immediately-consumed non-escaping SemMapFilter/generator",
        required_guards="Single-use generator/list, no GC/monitoring observers, side-effect-free stage",
        equivalence="fold(f, filter(p2, map(g, filter(p1, xs)))) == fold(f o g, filter(p1 & (p2 o g), xs))",
        cost_delta="Eliminates O(n) intermediate container allocation and loop pass",
        fallback="Fall back to CPython if stage escapes or raises before consumption",
    ),
    RewriteRuleSpec(
        name="reduction_hoist_invariant",
        applicability="EXACT_INT additive reduction over affine expression a * f(x) + b with loop-invariant a, b",
        required_guards="Exact int inputs, pure f(x)",
        equivalence="sum(a*f(x) + b) == a*sum(f(x)) + b*len(domain)",
        cost_delta="Reduces per-iteration multiply/add to O(1) post-reduction step",
        fallback="Deopt on overflow or non-exact int",
    ),
    RewriteRuleSpec(
        name="modular_normalize",
        applicability="MODULAR_INT expressions with constant positive modulus M",
        required_guards="Exact int inputs and M > 0",
        equivalence="((a % M) + (b % M)) % M == (a + b) % M; ((a % M) * (b % M)) % M == (a * b) % M",
        cost_delta="Removes redundant inner modulo operations",
        fallback="Preserve exact Python floor-mod semantics on fallback",
    ),
)


# =============================================================================
# Multivariate Exact Polynomial Algebra (Z[v_1, ..., v_k])
# =============================================================================


def _poly_normalize_dict(terms: dict[tuple[tuple[str, int], ...], int | Fraction], budget: SemanticBudget) -> SemPoly | None:
    cleaned = tuple(sorted((m, c) for m, c in terms.items() if c != 0))
    if len(cleaned) > budget.max_poly_terms:
        return None
    for mon, c in cleaned:
        deg = sum(p for _, p in mon)
        if deg > budget.max_poly_degree:
            return None
        num = c.numerator if isinstance(c, Fraction) else c
        if abs(num).bit_length() > 120:
            return None
    return SemPoly(terms=cleaned, semantics=ArithmeticSemantics.EXACT_INT)


def _poly_const(v: int | Fraction) -> SemPoly:
    if v == 0:
        return SemPoly(terms=(), semantics=ArithmeticSemantics.EXACT_INT)
    return SemPoly(terms=(((), v),), semantics=ArithmeticSemantics.EXACT_INT)


def _poly_var(name: str) -> SemPoly:
    return SemPoly(terms=((((name, 1),), 1),), semantics=ArithmeticSemantics.EXACT_INT)


def _poly_add(a: SemPoly, b: SemPoly, budget: SemanticBudget, sign: int = 1) -> SemPoly | None:
    acc: dict[tuple[tuple[str, int], ...], int | Fraction] = dict(a.terms)
    for mon, c in b.terms:
        acc[mon] = acc.get(mon, 0) + c * sign
    return _poly_normalize_dict(acc, budget)


def _poly_mul(a: SemPoly, b: SemPoly, budget: SemanticBudget) -> SemPoly | None:
    acc: dict[tuple[tuple[str, int], ...], int | Fraction] = {}
    for ma, ca in a.terms:
        for mb, cb in b.terms:
            merged: dict[str, int] = dict(ma)
            for v, p in mb:
                merged[v] = merged.get(v, 0) + p
            mon = tuple(sorted(merged.items()))
            acc[mon] = acc.get(mon, 0) + ca * cb
    return _poly_normalize_dict(acc, budget)


def expr_to_poly(
    expr: SemExpr,
    var_map: dict[SemExpr, str],
    budget: SemanticBudget | None = None,
) -> SemPoly | None:
    """Convert an exact integer/rational ring expression to canonical `SemPoly`, or None."""
    b = budget or SemanticBudget()
    return _expr_to_poly_rec(expr, var_map, b, 0)


def _expr_to_poly_rec(
    expr: SemExpr,
    var_map: dict[SemExpr, str],
    budget: SemanticBudget,
    depth: int,
) -> SemPoly | None:
    if depth > budget.max_depth:
        return None
    if expr.semantics == ArithmeticSemantics.IEEE_F64:
        return None
    if isinstance(expr, SemPoly):
        return expr
    if expr in var_map:
        return _poly_var(var_map[expr])
    if isinstance(expr, SemConst):
        if type(expr.value) is int:
            return _poly_const(expr.value)
        if type(expr.value) is Fraction:
            return _poly_const(expr.value)
        return None
    if isinstance(expr, SemVar):
        return _poly_var(expr.name)
    if isinstance(expr, SemParam):
        return _poly_var(f"$p{expr.index}")
    if isinstance(expr, SemUnaryOp):
        inner = _expr_to_poly_rec(expr.operand, var_map, budget, depth + 1)
        if inner is None:
            return None
        if expr.op == "neg":
            return _poly_add(_poly_const(0), inner, budget, sign=-1)
        if expr.op == "pos":
            return inner
        return None
    if isinstance(expr, SemBinOp):
        if expr.op in ("+", "-", "*"):
            lp = _expr_to_poly_rec(expr.left, var_map, budget, depth + 1)
            rp = _expr_to_poly_rec(expr.right, var_map, budget, depth + 1)
            if lp is None or rp is None:
                return None
            if expr.op == "+":
                return _poly_add(lp, rp, budget, sign=1)
            if expr.op == "-":
                return _poly_add(lp, rp, budget, sign=-1)
            return _poly_mul(lp, rp, budget)
        if expr.op == "**" and isinstance(expr.right, SemConst) and type(expr.right.value) is int:
            exp = expr.right.value
            if not (0 <= exp <= budget.max_poly_degree):
                return None
            base = _expr_to_poly_rec(expr.left, var_map, budget, depth + 1)
            if base is None:
                return None
            out = _poly_const(1)
            for _ in range(exp):
                out = _poly_mul(out, base, budget)
                if out is None:
                    return None
            return out
    return None


# =============================================================================
# Bounded Rewriter Engine
# =============================================================================


class SemanticRewriter:
    """Bounded bottom-up algebraic rewriter preserving exact vs float semantics."""

    def __init__(self, budget: SemanticBudget | None = None) -> None:
        self.budget = budget or SemanticBudget()
        self.steps: int = 0
        self.applied: list[str] = []
        self._cse_table: dict[SemExpr, SemExpr] = {}

    def _record(self, rule_name: str) -> None:
        self.steps += 1
        if rule_name not in self.applied:
            self.applied.append(rule_name)

    def rewrite_function(self, fn: SemanticFunction) -> SemanticFunction:
        self.steps = 0
        self.applied = []
        self._cse_table.clear()
        new_body = self.rewrite_body(fn.body)
        fn.body = new_body
        for r in self.applied:
            if r not in fn.rewrites_applied:
                fn.rewrites_applied.append(r)
        return fn

    def rewrite_body(self, body: SemBody) -> SemBody:
        if isinstance(body, SemExpr):
            return self.rewrite_expr(body)
        if isinstance(body, SemReduction):
            elem = self.rewrite_expr(body.elem_expr)
            pred = self.rewrite_expr(body.predicate) if body.predicate is not None else None
            seed = self.rewrite_expr(body.seed)
            # Predicate constant folding: False -> constant seed!
            if isinstance(pred, SemConst) and pred.value is False and body.effects.is_side_effect_free:
                self._record("predicate_simplify_exact")
                return seed
            if isinstance(pred, SemConst) and pred.value is True:
                self._record("predicate_simplify_exact")
                pred = None
            # Try exact polynomial normalization on exact integer additive reductions
            if body.op == "add" and body.semantics in _EXACT_INT_DOMAINS:
                poly = expr_to_poly(elem, {}, self.budget)
                if poly is not None and not isinstance(elem, SemPoly):
                    self._record("poly_normalize")
                    elem = poly
            return SemReduction(
                op=body.op,
                domain=body.domain,
                elem_expr=elem,
                predicate=pred,
                seed=seed,
                semantics=body.semantics,
                float_order=body.float_order,
                laziness=body.laziness,
                finish_op=body.finish_op,
                effects=body.effects,
            )
        if isinstance(body, SemNestedBatch):
            inner = self.rewrite_body(body.inner)
            return SemNestedBatch(
                outer_domain=body.outer_domain,
                inner=inner,  # type: ignore[arg-type]
                container=body.container,
                effects=body.effects,
            )
        if isinstance(body, SemMapFilter):
            elem = self.rewrite_expr(body.elem_expr)
            pred = self.rewrite_expr(body.predicate) if body.predicate is not None else None
            key = self.rewrite_expr(body.key_expr) if body.key_expr is not None else None
            return SemMapFilter(
                domain=body.domain,
                elem_expr=elem,
                predicate=pred,
                key_expr=key,
                container=body.container,
                laziness=body.laziness,
                effects=body.effects,
            )
        return body

    def rewrite_expr(self, expr: SemExpr, depth: int = 0) -> SemExpr:
        if depth > self.budget.max_depth or self.steps >= self.budget.max_rewrite_steps:
            return expr

        # CSE canonicalization for pure expressions
        if expr.effects.is_pure_arithmetic and expr in self._cse_table:
            return self._cse_table[expr]

        out = self._rewrite_node(expr, depth)
        if out.effects.is_pure_arithmetic and len(self._cse_table) < self.budget.max_egraph_nodes:
            self._cse_table[expr] = out
            self._cse_table[out] = out
        return out

    def _rewrite_node(self, expr: SemExpr, depth: int) -> SemExpr:
        if isinstance(expr, (SemConst, SemParam, SemVar, SemPoly)):
            return expr

        if isinstance(expr, SemUnaryOp):
            opnd = self.rewrite_expr(expr.operand, depth + 1)
            # Double negation / unary plus on exact int
            if expr.op == "pos" and opnd.semantics in _EXACT_INT_DOMAINS:
                self._record("int_identity_simplify")
                return opnd
            if expr.op == "neg" and isinstance(opnd, SemUnaryOp) and opnd.op == "neg" and opnd.semantics in _EXACT_INT_DOMAINS:
                self._record("int_identity_simplify")
                return opnd.operand
            # Constant folding
            if isinstance(opnd, SemConst):
                v = opnd.value
                if expr.op == "neg" and type(v) is int:
                    self._record("const_fold_exact")
                    return SemConst.make(-v)
                if expr.op == "abs" and type(v) is int:
                    self._record("const_fold_exact")
                    return SemConst.make(abs(v))
                if expr.op == "not" and type(v) in (bool, int):
                    self._record("const_fold_exact")
                    return SemConst.make(not v)
            # Predicate negation on exact int comparisons (NEVER floats!)
            if expr.op == "not" and isinstance(opnd, SemCompare):
                if opnd.left.semantics in _EXACT_INT_DOMAINS and opnd.right.semantics in _EXACT_INT_DOMAINS:
                    flip = {"<": ">=", "<=": ">", ">": "<=", ">=": "<", "==": "!=", "!=": "=="}.get(opnd.op)
                    if flip is not None:
                        self._record("predicate_simplify_exact")
                        return SemCompare(op=flip, left=opnd.left, right=opnd.right, effects=opnd.effects)
            if opnd is expr.operand:
                return expr
            return SemUnaryOp(op=expr.op, operand=opnd, semantics=expr.semantics, bounds=expr.bounds, effects=opnd.effects)

        if isinstance(expr, SemBinOp):
            left = self.rewrite_expr(expr.left, depth + 1)
            right = self.rewrite_expr(expr.right, depth + 1)
            op = expr.op
            sem = expr.semantics

            # 1. Exact int constant folding
            if isinstance(left, SemConst) and isinstance(right, SemConst):
                lv, rv = left.value, right.value
                if type(lv) is int and type(rv) is int and sem in _EXACT_INT_DOMAINS | {ArithmeticSemantics.MODULAR_INT}:
                    folded = _eval_exact_int_binop(op, lv, rv)
                    if folded is not None:
                        self._record("const_fold_exact")
                        return SemConst.make(folded)
                if type(lv) is float and type(rv) is float and sem == ArithmeticSemantics.IEEE_F64:
                    folded = _eval_safe_f64_binop(op, lv, rv)
                    if folded is not None:
                        self._record("const_fold_f64_safe")
                        return SemConst.make(folded)

            # 2. IEEE-754 safe strength reduction: x ** 2 -> x * x (bit-exact in IEEE-754)
            if sem == ArithmeticSemantics.IEEE_F64 and op == "**" and isinstance(right, SemConst) and right.value in (2, 2.0):
                self._record("f64_pow2_strength_reduce")
                return SemBinOp(
                    op="*", left=left, right=left, semantics=ArithmeticSemantics.IEEE_F64,
                    effects=left.effects, float_order=FloatOrder.STRICT_LEFT_TO_RIGHT,
                )

            # 3. Exact integer identities (NEVER applied to IEEE_F64!)
            if sem in _EXACT_INT_DOMAINS and left.effects.is_pure_arithmetic and right.effects.is_pure_arithmetic:
                if op == "+":
                    if isinstance(right, SemConst) and right.value == 0 and type(right.value) is int:
                        self._record("int_identity_simplify")
                        return left
                    if isinstance(left, SemConst) and left.value == 0 and type(left.value) is int:
                        self._record("int_identity_simplify")
                        return right
                elif op == "-":
                    if isinstance(right, SemConst) and right.value == 0 and type(right.value) is int:
                        self._record("int_identity_simplify")
                        return left
                    if left == right:
                        self._record("int_identity_simplify")
                        return SemConst.make(0)
                elif op == "*":
                    if isinstance(right, SemConst) and type(right.value) is int:
                        if right.value == 1:
                            self._record("int_identity_simplify")
                            return left
                        if right.value == 0:
                            self._record("int_identity_simplify")
                            return SemConst.make(0)
                    if isinstance(left, SemConst) and type(left.value) is int:
                        if left.value == 1:
                            self._record("int_identity_simplify")
                            return right
                        if left.value == 0:
                            self._record("int_identity_simplify")
                            return SemConst.make(0)
                elif op == "**" and isinstance(right, SemConst) and type(right.value) is int:
                    if right.value == 0:
                        self._record("int_identity_simplify")
                        return SemConst.make(1)
                    if right.value == 1:
                        self._record("int_identity_simplify")
                        return left

            # 4. Modular arithmetic normalization
            if op == "%" and isinstance(right, SemConst) and type(right.value) is int and right.value > 0:
                m = right.value
                if isinstance(left, SemBinOp) and left.op == "%" and left.right == right:
                    self._record("modular_normalize")
                    return left

            if left is expr.left and right is expr.right:
                return expr
            return SemBinOp(
                op=op, left=left, right=right, semantics=expr.semantics,
                bounds=expr.bounds, effects=left.effects | right.effects,
                float_order=expr.float_order, modulus=expr.modulus,
            )

        if isinstance(expr, SemCompare):
            left = self.rewrite_expr(expr.left, depth + 1)
            right = self.rewrite_expr(expr.right, depth + 1)
            if isinstance(left, SemConst) and isinstance(right, SemConst):
                if type(left.value) is int and type(right.value) is int:
                    res = _eval_cmp(expr.op, left.value, right.value)
                    if res is not None:
                        self._record("predicate_simplify_exact")
                        return SemConst.make(res)
            if left is expr.left and right is expr.right:
                return expr
            return SemCompare(op=expr.op, left=left, right=right, effects=left.effects | right.effects)

        if isinstance(expr, SemSelect):
            cond = self.rewrite_expr(expr.cond, depth + 1)
            wt = self.rewrite_expr(expr.when_true, depth + 1)
            wf = self.rewrite_expr(expr.when_false, depth + 1)
            if isinstance(cond, SemConst) and type(cond.value) is bool:
                self._record("predicate_simplify_exact")
                return wt if cond.value else wf
            if wt == wf and cond.effects.is_pure_arithmetic:
                self._record("cse_dedup")
                return wt
            if cond is expr.cond and wt is expr.when_true and wf is expr.when_false:
                return expr
            return SemSelect(
                cond=cond, when_true=wt, when_false=wf,
                semantics=expr.semantics, bounds=expr.bounds,
                effects=cond.effects | wt.effects | wf.effects,
            )

        if isinstance(expr, SemSubscript):
            base = self.rewrite_expr(expr.base, depth + 1)
            idx = self.rewrite_expr(expr.index, depth + 1)
            if base is expr.base and idx is expr.index:
                return expr
            return SemSubscript(base=base, index=idx, semantics=expr.semantics, bounds=expr.bounds, effects=expr.effects)

        if isinstance(expr, SemCall):
            new_args = tuple(self.rewrite_expr(a, depth + 1) for a in expr.args)
            if all(a is b for a, b in zip(new_args, expr.args)):
                return expr
            return SemCall(
                callee_name=expr.callee_name, args=new_args, resolved_fn=expr.resolved_fn,
                receiver=expr.receiver, semantics=expr.semantics, bounds=expr.bounds, effects=expr.effects,
            )

        return expr


def _eval_exact_int_binop(op: str, a: int, b: int) -> int | None:
    if op == "+":
        res = a + b
    elif op == "-":
        res = a - b
    elif op == "*":
        res = a * b
    elif op == "//":
        if b == 0:
            return None
        res = a // b
    elif op == "%":
        if b == 0:
            return None
        res = a % b
    elif op == "**":
        if b < 0 or b > 16:
            return None
        res = a ** b
    elif op == "&":
        res = a & b
    elif op == "|":
        res = a | b
    elif op == "^":
        res = a ^ b
    else:
        return None
    if abs(res).bit_length() > 128:
        return None
    return res


def _eval_safe_f64_binop(op: str, a: float, b: float) -> float | None:
    import math
    if not (math.isfinite(a) and math.isfinite(b)) or a == 0.0 or b == 0.0:
        return None
    if op == "+":
        res = a + b
    elif op == "-":
        res = a - b
    elif op == "*":
        res = a * b
    elif op == "/":
        res = a / b
    else:
        return None
    return res if math.isfinite(res) and res != 0.0 else None


def _eval_cmp(op: str, a: int, b: int) -> bool | None:
    if op == "<":
        return a < b
    if op == "<=":
        return a <= b
    if op == "==":
        return a == b
    if op == "!=":
        return a != b
    if op == ">":
        return a > b
    if op == ">=":
        return a >= b
    return None
