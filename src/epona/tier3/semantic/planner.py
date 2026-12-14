"""Phase 5 & 8: Cost-aware and hardware-aware automatic algorithm selection planner.

Maps normalized Guarded Semantic IR computations onto Epona's existing and
frontier native Zig backends, preferring asymptotic complexity reductions
(O(n)->O(1), O(nm)->O(n+m), O(nk)->O(n), O(n^2)->O(n log n)) while accounting
for input size, data distribution, conversion overhead, SIMD width, cache
behavior, and exact semantic/guard contracts.
"""

from __future__ import annotations

import builtins as _builtins
import types
from dataclasses import dataclass
from typing import Any, Callable

from epona.native_loader import CORE_AVAILABLE, GUARD_FALLBACK, HOOK_AVAILABLE, core, hook
from epona.tier3.moment_ir import MomentIR
from epona.tier3.semantic.ir import (
    ArithmeticSemantics,
    GuardSet,
    SemBinOp,
    SemBitParallel,
    SemCompare,
    SemConst,
    SemConvolution,
    SemDP,
    SemExpr,
    SemFieldAccess,
    SemGeometry,
    SemGroupBy,
    SemNestedBatch,
    SemParam,
    SemPoly,
    SemPrefixScan,
    SemRangeQueryBatch,
    SemReduction,
    SemUnaryOp,
    SemVar,
    SemanticFunction,
)
from epona.tier3.semantic.rewriter import expr_to_poly

_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


@dataclass(frozen=True, slots=True)
class HardwareProfile:
    """Target architecture and vector/cache characteristics queried from `_epona_core`."""

    arch: str          # "x86_64" | "aarch64" | "portable"
    simd_u8_lanes: int
    simd_i64_lanes: int
    l1_kib: int
    simd_min_elems: int = 32
    spatial_grid_min_pairs: int = 8192
    ntt_crossover: int = 256


_CACHED_HW: HardwareProfile | None = None


def get_hardware_profile() -> HardwareProfile:
    global _CACHED_HW
    if _CACHED_HW is None:
        if CORE_AVAILABLE and hasattr(core, "hardware_caps"):
            arch_id, u8_l, i64_l, l1 = core.hardware_caps()
            arch = {1: "x86_64", 2: "aarch64"}.get(arch_id, "portable")
            _CACHED_HW = HardwareProfile(
                arch=arch,
                simd_u8_lanes=max(16, int(u8_l)),
                simd_i64_lanes=max(2, int(i64_l)),
                l1_kib=max(16, int(l1)),
                simd_min_elems=32 if arch == "x86_64" else 16,
            )
        else:
            _CACHED_HW = HardwareProfile(arch="portable", simd_u8_lanes=16, simd_i64_lanes=2, l1_kib=32)
    return _CACHED_HW


@dataclass(slots=True)
class ExecutionPlan:
    """Selected algorithm, native runner, complexity proof, and cost estimate."""

    strategy: str
    backend: str
    complexity_before: str
    complexity_after: str
    runner: Any  # Python callable or direct PyCapsule
    is_capsule: bool
    guards: GuardSet
    estimated_stock_ns: float
    estimated_native_ns: float
    hardware: HardwareProfile
    reason: str
    moment_ir: MomentIR | None = None
    inlined_functions: tuple[str, ...] = ()
    rewrites_applied: tuple[str, ...] = ()

    @property
    def expected_speedup(self) -> float:
        return self.estimated_stock_ns / max(self.estimated_native_ns, 1.0)

    def describe(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "backend": self.backend,
            "complexity": f"{self.complexity_before} -> {self.complexity_after}",
            "estimated_stock_ns": round(self.estimated_stock_ns, 1),
            "estimated_native_ns": round(self.estimated_native_ns, 1),
            "expected_speedup": round(self.expected_speedup, 2),
            "hardware_arch": self.hardware.arch,
            "simd_i64_lanes": self.hardware.simd_i64_lanes,
            "inlined_functions": list(self.inlined_functions),
            "rewrites_applied": list(self.rewrites_applied),
            "reason": self.reason,
        }


def _eval_bound_operand(expr: SemExpr | None, n_params: int) -> int | tuple[int] | None:
    """Convert range bound expression to literal int or `(param_idx,)` operand."""
    if expr is None:
        return None
    if isinstance(expr, SemConst) and type(expr.value) is int and _I64_MIN <= expr.value <= _I64_MAX:
        return expr.value
    if isinstance(expr, SemParam) and 0 <= expr.index < n_params:
        return (expr.index,)
    return None


def _resolve_op(op: int | tuple[int], args: tuple[Any, ...]) -> Any:
    return args[op[0]] if type(op) is tuple else op


def _plain_field(obj, attr):
    # Never invoke a user descriptor to decide whether to skip a Python loop.
    cls = type(obj)
    if type(cls) is not type:
        return None
    for base in cls.__mro__:
        if base is object:
            break
        d = vars(base)
        if attr in d or "__getattribute__" in d or "__getattr__" in d:
            return None
        if "__dict__" in d and type(d["__dict__"]) is not types.GetSetDescriptorType:
            return None
    fields = getattr(obj, "__dict__", None)
    return fields.get(attr) if type(fields) is dict else None


def _make_guarded_runner(guards: GuardSet, fn: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a native kernel runner with fast runtime `GuardSet.is_valid()` + instance-shadow checks."""
    g_bindings = tuple(guards.global_bindings)
    f_guards = tuple(guards.func_guards)
    c_guards = tuple(guards.cell_guards)
    cls_guards = tuple(guards.class_guards)
    inst_checks = tuple(guards.instance_method_checks)
    has_slow_guards = bool(guards.check_gc or guards.watched_codes or cls_guards or c_guards)

    if not f_guards and not has_slow_guards and not g_bindings and not inst_checks:
        return fn

    def guarded(*args: Any) -> Any:
        if not guards.is_valid():
            return GUARD_FALLBACK
        if inst_checks:
            for pidx, expected_cls, attr_name in inst_checks:
                if pidx >= len(args):
                    return GUARD_FALLBACK
                obj = args[pidx]
                if type(obj) is not expected_cls:
                    return GUARD_FALLBACK
                od = getattr(obj, "__dict__", None)
                if od is not None and attr_name in od:
                    return GUARD_FALLBACK
        return fn(*args)

    return guarded


class SemanticPlanner:
    """Selects the mathematically optimal native backend for a rewritten `SemanticFunction`."""

    def __init__(
        self,
        hw: HardwareProfile | None = None,
        *,
        enable_incremental: bool = False,
        allow_rewrites: bool = True,
    ) -> None:
        self.hw = hw or get_hardware_profile()
        self.enable_incremental = enable_incremental
        self.allow_rewrites = allow_rewrites

    def plan(self, sem_fn: SemanticFunction, sample_args: tuple[Any, ...]) -> ExecutionPlan | None:
        if not CORE_AVAILABLE:
            return None
        body = sem_fn.body

        if isinstance(body, SemReduction):
            p = (
                self._plan_range_poly_reduction(sem_fn, body, sample_args)
                or self._plan_single_domain_poly(sem_fn, body, sample_args)
                or self._plan_filtered_affine_reduction(sem_fn, body, sample_args)
                or self._plan_zip_reduction(sem_fn, body, sample_args)
            )
            if p is not None:
                return p

        if isinstance(body, SemNestedBatch):
            p = self._plan_two_domain_moment_batch(sem_fn, body, sample_args)
            if p is not None:
                return p

        if isinstance(body, SemDP):
            if body.op == "edit_distance":
                return self._plan_edit_distance(sem_fn, body, sample_args)
            return self._plan_sliding_window(sem_fn, body, sample_args)

        if isinstance(body, SemRangeQueryBatch):
            return self._plan_range_query_batch(sem_fn, body, sample_args)

        if isinstance(body, SemGeometry):
            return self._plan_spatial_2d(sem_fn, body, sample_args)

        if isinstance(body, SemConvolution):
            return self._plan_convolution(sem_fn, body, sample_args)

        if isinstance(body, SemBitParallel):
            return self._plan_bit_parallel(sem_fn, body, sample_args)

        if isinstance(body, SemGroupBy):
            return self._plan_groupby(sem_fn, body, sample_args)

        if isinstance(body, SemPrefixScan):
            return self._plan_prefix_scan(sem_fn, body, sample_args)

        return None

    # ------------------------------------------------------------------
    # Plan 1: O(n) -> O(1) Exact Faulhaber / Affine Range Polynomial Sum
    # ------------------------------------------------------------------
    def _plan_range_poly_reduction(
        self,
        sem_fn: SemanticFunction,
        red: SemReduction,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if red.op != "add" or red.predicate is not None or red.domain.kind != "range":
            return None
        if red.semantics not in (ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOUNDED_I64):
            return None
        if len(red.domain.var_names) != 1:
            return None

        start_op = _eval_bound_operand(red.domain.start, len(sem_fn.params))
        stop_op = _eval_bound_operand(red.domain.stop, len(sem_fn.params))
        step_op = _eval_bound_operand(red.domain.step, len(sem_fn.params))
        seed_op = _eval_bound_operand(red.seed, len(sem_fn.params))
        if None in (start_op, stop_op, step_op, seed_op):
            return None

        ivar = red.domain.var_names[0]
        poly = red.elem_expr if isinstance(red.elem_expr, SemPoly) else (expr_to_poly(red.elem_expr, {}) if self.allow_rewrites else None)
        if poly is None:
            return None
        coeffs = poly.to_univariate_coeffs(ivar, max_deg=3)
        if coeffs is None:
            return None
        c0, c1, c2, c3 = coeffs
        if any(not (_I64_MIN <= c <= _I64_MAX) for c in coeffs):
            return None

        # Estimate trip count on sample_args
        try:
            s0 = _resolve_op(start_op, sample_args)
            s1 = _resolve_op(stop_op, sample_args)
            st = _resolve_op(step_op, sample_args)
            if type(s0) is not int or type(s1) is not int or type(st) is not int or st == 0:
                return None
            trips = len(range(s0, s1, st))
        except Exception:
            return None

        stock_ns = 80.0 + trips * (65.0 + 40.0 * len(sem_fn.inlined_functions))
        native_ns = 180.0  # O(1) closed-form Faulhaber i256
        finish = red.finish_op

        if c2 != 0 or c3 != 0:
            plan_tuple = (start_op, stop_op, step_op, seed_op, c3, c2, c1, c0)
            if not sem_fn.guards.func_guards and not sem_fn.guards.cell_guards and not sem_fn.guards.class_guards and finish is None and hasattr(core, "make_poly_kernel"):
                cap = core.make_poly_kernel(plan_tuple)
                if cap is not None:
                    return ExecutionPlan(
                        strategy="closed_form:faulhaber_direct",
                        backend="precompiled:math_wide",
                        complexity_before="O(n)",
                        complexity_after="O(1)",
                        runner=cap,
                        is_capsule=True,
                        guards=sem_fn.guards,
                        estimated_stock_ns=stock_ns,
                        estimated_native_ns=95.0,
                        hardware=self.hw,
                        reason=f"O(1) exact i256 Faulhaber polynomial range sum (coeffs={coeffs})",
                        inlined_functions=sem_fn.inlined_functions,
                        rewrites_applied=tuple(sem_fn.rewrites_applied),
                    )

            def run_poly(*args: Any) -> Any:
                for x in args:
                    if type(x) is not int:
                        return GUARD_FALLBACK
                res = core.try_poly_range_sum(
                    _resolve_op(start_op, args),
                    _resolve_op(stop_op, args),
                    _resolve_op(step_op, args),
                    _resolve_op(seed_op, args),
                    c3, c2, c1, c0,
                )
                if res is GUARD_FALLBACK:
                    return GUARD_FALLBACK
                return res ** 0.5 if finish == "sqrt" else res

            return ExecutionPlan(
                strategy="closed_form:faulhaber",
                backend="precompiled:math_wide",
                complexity_before="O(n)",
                complexity_after="O(1)",
                runner=_make_guarded_runner(sem_fn.guards, run_poly),
                is_capsule=False,
                guards=sem_fn.guards,
                estimated_stock_ns=stock_ns,
                estimated_native_ns=native_ns,
                hardware=self.hw,
                reason=f"Interprocedural O(1) exact i256 Faulhaber range sum (coeffs={coeffs})",
                inlined_functions=sem_fn.inlined_functions,
                rewrites_applied=tuple(sem_fn.rewrites_applied),
            )
        else:
            plan_tuple = (start_op, stop_op, step_op, c1, c0, seed_op)

            def run_affine(*args: Any) -> Any:
                for x in args:
                    if type(x) is not int:
                        return GUARD_FALLBACK
                res = core._try_affine_range_sum(plan_tuple, *args)
                if res is GUARD_FALLBACK:
                    return GUARD_FALLBACK
                return res ** 0.5 if finish == "sqrt" else res

            return ExecutionPlan(
                strategy="closed_form:affine",
                backend="precompiled:kernels",
                complexity_before="O(n)",
                complexity_after="O(1)",
                runner=_make_guarded_runner(sem_fn.guards, run_affine),
                is_capsule=False,
                guards=sem_fn.guards,
                estimated_stock_ns=stock_ns,
                estimated_native_ns=native_ns,
                hardware=self.hw,
                reason=f"Interprocedural O(1) exact affine range sum (scale={c1}, bias={c0})",
                inlined_functions=sem_fn.inlined_functions,
                rewrites_applied=tuple(sem_fn.rewrites_applied),
            )

    # ------------------------------------------------------------------
    # Plan 2: O(n) Single-Domain Exact Polynomial Reduction (`MomentIR`)
    #   e.g. `sum(normalize(x) ** 2 for x in values)` -> Zig SIMD i256
    # ------------------------------------------------------------------
    def _plan_single_domain_poly(
        self,
        sem_fn: SemanticFunction,
        red: SemReduction,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if (
            red.op != "add"
            or red.predicate is not None
            or red.domain.kind != "seq"
            or len(red.domain.sources) != 1
            or len(red.domain.var_names) != 1
        ):
            return None
        if not (isinstance(red.domain.sources[0], SemParam) and hasattr(core, "_aggregate_region") and HOOK_AVAILABLE and hasattr(hook, "_aggregate_provider")):
            return None
        if red.semantics == ArithmeticSemantics.IEEE_F64:
            return None

        src_idx = red.domain.sources[0].index
        seq = sample_args[src_idx]
        if type(seq) not in (list, tuple):
            return None
        if seq and type(seq[0]) is not int:
            return None

        v_name = red.domain.var_names[0]
        seed_op = _eval_bound_operand(red.seed, len(sem_fn.params))
        if seed_op is None:
            return None

        # Try direct constant-coefficient polynomial first
        poly = red.elem_expr if isinstance(red.elem_expr, SemPoly) else (expr_to_poly(red.elem_expr, {}) if self.allow_rewrites else None)
        proj = poly.to_moment_projection(v_name, None) if poly is not None else None
        if proj is None and not self.allow_rewrites:
            return None

        # General LICM: hoist loop-invariant SemParam / SemFieldAccess(SemParam) leaves
        # (from hoisted pure helper calls or stable class methods like `scaler.transform(x)`)
        hoisted_evals: list[tuple[str, Callable[[tuple[Any, ...]], Any]]] = []
        param_poly: SemPoly | None = None
        if proj is None:
            hoisted_map: dict[tuple[Any, ...], str] = {}
            hoisted_exprs: list[tuple[str, Callable[[tuple[Any, ...]], Any]]] = []

            def _hoist_expr(e: SemExpr) -> SemExpr | None:
                if e.semantics == ArithmeticSemantics.IEEE_F64:
                    return None
                if isinstance(e, SemConst):
                    return e if type(e.value) is int else None
                if isinstance(e, SemVar):
                    return e if e.name == v_name else None
                if isinstance(e, SemParam):
                    if e.index == src_idx:
                        return None
                    key = ("param", e.index)
                    if key not in hoisted_map:
                        if type(sample_args[e.index]) is not int:
                            return None
                        nm = f"__inv_{len(hoisted_exprs)}"
                        hoisted_map[key] = nm
                        pidx = e.index
                        hoisted_exprs.append((nm, lambda args, i=pidx: args[i]))
                    return SemVar(name=hoisted_map[key], domain_id=-1, role="inv", semantics=ArithmeticSemantics.EXACT_INT)
                if isinstance(e, SemFieldAccess) and e.is_attr and len(e.path) == 1 and isinstance(e.base, SemParam):
                    pidx = e.base.index
                    attr = e.path[0]
                    if pidx == src_idx or not isinstance(attr, str):
                        return None
                    # Verify sample attribute is an exact int (and receiver has no custom __getattr__)
                    sval = _plain_field(sample_args[pidx], attr)
                    if type(sval) is not int:
                        return None
                    key = ("attr", pidx, attr)
                    if key not in hoisted_map:
                        nm = f"__inv_{len(hoisted_exprs)}"
                        hoisted_map[key] = nm
                        hoisted_exprs.append((nm, lambda args, i=pidx, a=attr: _plain_field(args[i], a)))
                    return SemVar(name=hoisted_map[key], domain_id=-1, role="inv", semantics=ArithmeticSemantics.EXACT_INT)
                if isinstance(e, SemUnaryOp) and e.op in ("neg", "pos"):
                    sub = _hoist_expr(e.operand)
                    if sub is None:
                        return None
                    return SemUnaryOp(op=e.op, operand=sub, semantics=ArithmeticSemantics.EXACT_INT, effects=e.effects)
                if isinstance(e, SemBinOp) and e.op in ("+", "-", "*", "**"):
                    l = _hoist_expr(e.left)
                    r = _hoist_expr(e.right)
                    if l is None or r is None:
                        return None
                    return SemBinOp(op=e.op, left=l, right=r, semantics=ArithmeticSemantics.EXACT_INT, effects=e.effects)
                return None

            if isinstance(red.elem_expr, SemPoly):
                # Rewriter already produced a multivariate SemPoly (e.g., over `(x, $p1)`);
                # bind non-loop variables that match `SemParam` names or `$p{idx}` directly.
                param_by_name = {}
                for p in sem_fn.params:
                    if p.index != src_idx:
                        param_by_name[p.name] = p.index
                        param_by_name[f"$p{p.index}"] = p.index
                used_vars = {vn for monom, _ in red.elem_expr.terms for vn, _ in monom if vn != v_name}
                if used_vars and all(vn in param_by_name and type(sample_args[param_by_name[vn]]) is int for vn in used_vars):
                    ok_deg = all(
                        sum(exp for vn, exp in monom if vn == v_name) <= 2
                        for monom, _ in red.elem_expr.terms
                    )
                    if ok_deg:
                        param_poly = red.elem_expr
                        hoisted_exprs = [(vn, lambda args, i=param_by_name[vn]: args[i]) for vn in sorted(used_vars)]
            if param_poly is None:
                rewritten = _hoist_expr(red.elem_expr)
                if rewritten is not None and hoisted_exprs:
                    from epona.tier3.semantic.ir import SemanticBudget
                    param_poly = expr_to_poly(rewritten, {}, SemanticBudget(max_poly_degree=4))
                    if param_poly is not None:
                        for monom, _ in param_poly.terms:
                            v_deg = 0
                            for vn, exp in monom:
                                if vn == v_name:
                                    v_deg = exp
                            if v_deg > 2:
                                param_poly = None
                                break
            if param_poly is None:
                return None
            hoisted_evals = hoisted_exprs

        n = len(seq)
        stock_ns = 120.0 + n * (55.0 + 70.0 * max(1, len(sem_fn.inlined_functions)))
        native_ns = 450.0 + n * (3.2 if self.hw.simd_i64_lanes >= 2 else 4.5)
        if n >= 16 and native_ns >= stock_ns * 0.9:
            return None

        provider = hook._aggregate_provider()
        finish = red.finish_op
        min_n = 32 if sem_fn.inlined_functions else 128

        if proj is not None:
            moment_ir = MomentIR((proj,), (), weighted=False, grouped=False)
            coeffs = moment_ir.lower()
            inc_cache = None
            if self.enable_incremental:
                from epona.tier3.semantic.incremental import ImmutableMomentCache
                inc_cache = ImmutableMomentCache(max_entries=16)

            def run_single_poly(*args: Any) -> Any:
                rows = args[src_idx]
                rt = type(rows)
                if rt is not list and rt is not tuple:
                    return GUARD_FALLBACK
                if len(rows) < min_n:
                    return GUARD_FALLBACK
                seed_v = _resolve_op(seed_op, args)
                if type(seed_v) is not int:
                    return GUARD_FALLBACK
                if inc_cache is not None and rt is tuple:
                    cached_val = inc_cache.eval_projection(rows, proj)
                    if cached_val is not None:
                        res = cached_val + seed_v
                        return res ** 0.5 if finish == "sqrt" else res
                res = core._aggregate_region(provider, rows, (), 8, 4 | 16, coeffs)
                if res is GUARD_FALLBACK:
                    return GUARD_FALLBACK
                if inc_cache is not None and rt is tuple:
                    inc_cache.record_from_rows(rows)
                if seed_v:
                    res = res + seed_v
                return res ** 0.5 if finish == "sqrt" else res

            return ExecutionPlan(
                strategy="moments:single_poly_incremental" if inc_cache is not None else "moments:single_poly",
                backend="precompiled:aggregation",
                complexity_before="O(n)",
                complexity_after="O(1) cached / O(n) SIMD" if inc_cache is not None else "O(n) SIMD i256",
                runner=_make_guarded_runner(sem_fn.guards, run_single_poly),
                is_capsule=False,
                guards=sem_fn.guards,
                estimated_stock_ns=stock_ns,
                estimated_native_ns=native_ns,
                hardware=self.hw,
                reason=f"Guarded polynomial reduction via MomentIR {proj} on Zig aggregation.zig",
                moment_ir=moment_ir,
                inlined_functions=sem_fn.inlined_functions,
                rewrites_applied=tuple(sem_fn.rewrites_applied),
            )

        # LICM parametric MomentIR path: evaluate hoisted loop-invariant coefficients ONCE per call!
        assert param_poly is not None
        terms_by_vdeg: tuple[list[tuple[int, tuple[tuple[str, int], ...]]], ...] = ([], [], [])
        for monom, coeff in param_poly.terms:
            v_deg = 0
            other_factors: list[tuple[str, int]] = []
            for vn, exp in monom:
                if vn == v_name:
                    v_deg = exp
                else:
                    other_factors.append((vn, exp))
            terms_by_vdeg[v_deg].append((coeff, tuple(other_factors)))
        t0_terms, t1_terms, t2_terms = tuple(terms_by_vdeg[0]), tuple(terms_by_vdeg[1]), tuple(terms_by_vdeg[2])
        hoisted_tuple = tuple(hoisted_evals)

        def _eval_coeff_list(tlist: tuple[tuple[int, tuple[tuple[str, int], ...]], ...], env_vals: dict[str, int]) -> int:
            acc = 0
            for c, facs in tlist:
                term = c
                for vn, exp in facs:
                    v = env_vals[vn]
                    term *= v if exp == 1 else (v * v if exp == 2 else v ** exp)
                acc += term
            return acc

        def run_licm_poly(*args: Any) -> Any:
            rows = args[src_idx]
            rt = type(rows)
            if rt is not list and rt is not tuple:
                return GUARD_FALLBACK
            if len(rows) < min_n:
                return GUARD_FALLBACK
            seed_v = _resolve_op(seed_op, args)
            if type(seed_v) is not int:
                return GUARD_FALLBACK
            env_vals: dict[str, int] = {}
            for nm, getter in hoisted_tuple:
                v = getter(args)
                if type(v) is not int or not (_I64_MIN <= v <= _I64_MAX):
                    return GUARD_FALLBACK
                env_vals[nm] = v
            c0 = _eval_coeff_list(t0_terms, env_vals)
            c1 = _eval_coeff_list(t1_terms, env_vals)
            c2 = _eval_coeff_list(t2_terms, env_vals)
            if not (
                _I64_MIN <= c0 <= _I64_MAX
                and _I64_MIN <= c1 <= _I64_MAX
                and _I64_MIN <= c2 <= _I64_MAX
            ):
                return GUARD_FALLBACK
            res = core._aggregate_region(provider, rows, (), 8, 4 | 16, (c0, c1, 0, c2, 0, 0))
            if res is GUARD_FALLBACK:
                return GUARD_FALLBACK
            if seed_v:
                res = res + seed_v
            return res ** 0.5 if finish == "sqrt" else res

        return ExecutionPlan(
            strategy="moments:licm_parametric_poly",
            backend="precompiled:aggregation",
            complexity_before="O(n)",
            complexity_after="O(1) LICM + O(n) SIMD i256",
            runner=_make_guarded_runner(sem_fn.guards, run_licm_poly),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason="LICM hoisted invariant helper/method coefficients -> Zig MomentIR SIMD i256",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied) + ("licm_hoist",),
        )

    # ------------------------------------------------------------------
    # Plan 3: O(n*m) -> O(n + m) Two-Domain Polynomial Batch (`MomentIR`)
    #   e.g. `[sum(dist_sq(v, c) for v in values) for c in centers]`
    # ------------------------------------------------------------------
    def _plan_two_domain_moment_batch(
        self,
        sem_fn: SemanticFunction,
        batch: SemNestedBatch,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        inner = batch.inner
        if not isinstance(inner, SemReduction):
            return None
        if (
            inner.op != "add"
            or inner.predicate is not None
            or inner.domain.kind != "seq"
            or batch.outer_domain.kind != "seq"
            or len(inner.domain.sources) != 1
            or len(batch.outer_domain.sources) != 1
            or len(inner.domain.var_names) != 1
            or len(batch.outer_domain.var_names) != 1
        ):
            return None
        if not (
            isinstance(inner.domain.sources[0], SemParam)
            and isinstance(batch.outer_domain.sources[0], SemParam)
            and hasattr(core, "_aggregate_region")
            and HOOK_AVAILABLE
            and hasattr(hook, "_aggregate_provider")
        ):
            return None
        if inner.semantics not in (ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOUNDED_I64):
            return None

        v_idx = inner.domain.sources[0].index
        q_idx = batch.outer_domain.sources[0].index
        if v_idx == q_idx:
            return None
        rows_s, qs_s = sample_args[v_idx], sample_args[q_idx]
        if type(rows_s) not in (list, tuple) or type(qs_s) not in (list, tuple):
            return None

        v_name = inner.domain.var_names[0]
        q_name = batch.outer_domain.var_names[0]
        poly = inner.elem_expr if isinstance(inner.elem_expr, SemPoly) else (expr_to_poly(inner.elem_expr, {}) if self.allow_rewrites else None)
        if poly is None:
            return None
        proj = poly.to_moment_projection(v_name, q_name)
        if proj is None:
            return None

        n, m = len(rows_s), len(qs_s)
        stock_ns = 200.0 + n * m * (55.0 + 70.0 * max(1, len(sem_fn.inlined_functions)))
        native_ns = 600.0 + (n + m) * 4.0
        moment_ir = MomentIR((proj,), (), weighted=False, grouped=False)
        coeffs = moment_ir.lower()
        provider = hook._aggregate_provider()

        def run_batch(*args: Any) -> Any:
            rows = args[v_idx]
            qs = args[q_idx]
            if type(rows) not in (list, tuple) or type(qs) not in (list, tuple):
                return GUARD_FALLBACK
            if len(rows) * len(qs) < 64:
                return GUARD_FALLBACK
            return core._aggregate_region(provider, rows, qs, 8, 0, coeffs)

        return ExecutionPlan(
            strategy="moments:two_domain_quadratic",
            backend="precompiled:aggregation",
            complexity_before="O(n*m)",
            complexity_after="O(n + m)",
            runner=_make_guarded_runner(sem_fn.guards, run_batch),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"Algebraic factorization O(n*m)->O(n+m) via MomentIR {proj}",
            moment_ir=moment_ir,
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 4: Filtered Affine / Threshold Sum (`try_fused_filter_affine_sum`)
    # ------------------------------------------------------------------
    def _plan_filtered_affine_reduction(
        self,
        sem_fn: SemanticFunction,
        red: SemReduction,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if (
            red.op != "add"
            or red.predicate is None
            or red.domain.kind != "seq"
            or len(red.domain.sources) != 1
            or len(red.domain.var_names) != 1
            or not isinstance(red.domain.sources[0], SemParam)
        ):
            return None
        if red.seed != SemConst.make(0) or red.finish_op is not None:
            return None
        pred = red.predicate
        cmp_to_code = {">": 1, ">=": 2, "<": 3, "<=": 4, "==": 5, "!=": 6}
        flip_op = {">": "<", ">=": "<=", "<": ">", "<=": ">=", "==": "==", "!=": "!="}
        if not isinstance(pred, SemCompare) or pred.op not in cmp_to_code:
            return None

        v_name = red.domain.var_names[0]
        thresh_op = None
        cmp_code = 0
        if isinstance(pred.left, SemVar) and pred.left.name == v_name:
            thresh_op = _eval_bound_operand(pred.right, len(sem_fn.params))
            cmp_code = cmp_to_code[pred.op]
        elif isinstance(pred.right, SemVar) and pred.right.name == v_name:
            thresh_op = _eval_bound_operand(pred.left, len(sem_fn.params))
            cmp_code = cmp_to_code[flip_op[pred.op]]
        if thresh_op is None or cmp_code == 0:
            return None

        poly = red.elem_expr if isinstance(red.elem_expr, SemPoly) else (expr_to_poly(red.elem_expr, {}) if self.allow_rewrites else None)
        if poly is None:
            return None
        coeffs = poly.to_univariate_coeffs(v_name, max_deg=1)
        if coeffs is None:
            return None
        bias, scale = coeffs
        src_idx = red.domain.sources[0].index
        seq = sample_args[src_idx]
        if type(seq) is not list:
            return None
        if not hasattr(core, "try_fused_filter_affine_sum_i64"):
            return None

        n = len(seq)
        stock_ns = 100.0 + n * (70.0 + 60.0 * len(sem_fn.inlined_functions))
        native_ns = 300.0 + n * 3.5

        def run_filtered(*args: Any) -> Any:
            rows = args[src_idx]
            if type(rows) is not list:
                return GUARD_FALLBACK
            th = _resolve_op(thresh_op, args)
            if type(th) is not int:
                return GUARD_FALLBACK
            return core.try_fused_filter_affine_sum_i64(rows, cmp_code, th, scale, bias)

        return ExecutionPlan(
            strategy="simd:filtered_affine_sum",
            backend="precompiled:kernels",
            complexity_before="O(n)",
            complexity_after="O(n) fused SIMD",
            runner=_make_guarded_runner(sem_fn.guards, run_filtered),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"Fused filtered affine sum (x > thresh -> {scale}*x + {bias})",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 5: Zip Reductions — Bit-Parallel Hamming Distance & SIMD Dot
    # ------------------------------------------------------------------
    def _plan_zip_reduction(
        self,
        sem_fn: SemanticFunction,
        red: SemReduction,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if red.op != "add" or red.predicate is not None or red.domain.kind != "zip":
            return None
        if len(red.domain.sources) != 2 or len(red.domain.var_names) != 2:
            return None
        s0, s1 = red.domain.sources
        if not (isinstance(s0, SemParam) and isinstance(s1, SemParam)):
            return None
        i0, i1 = s0.index, s1.index
        a_s, b_s = sample_args[i0], sample_args[i1]
        vn0, vn1 = red.domain.var_names

        # 5a. Bit-parallel SIMD Hamming distance over bytes / bytearray / ASCII str
        if (
            isinstance(red.elem_expr, SemCompare)
            and red.elem_expr.op == "!="
            and isinstance(red.elem_expr.left, SemVar)
            and isinstance(red.elem_expr.right, SemVar)
            and {red.elem_expr.left.name, red.elem_expr.right.name} == {vn0, vn1}
            and red.seed == SemConst.make(0)
            and type(a_s) in (bytes, bytearray, str)
            and type(b_s) is type(a_s)
            and hasattr(core, "_hamming_bytes")
        ):
            n = min(len(a_s), len(b_s))
            stock_ns = 120.0 + n * 65.0
            native_ns = 180.0 + n * (0.25 if self.hw.simd_u8_lanes >= 32 else 0.5)

            def run_hamming(*args: Any) -> Any:
                return core._hamming_bytes(args[i0], args[i1])

            return ExecutionPlan(
                strategy="bitparallel:hamming_simd",
                backend="precompiled:frontier",
                complexity_before="O(n)",
                complexity_after=f"O(n/{self.hw.simd_u8_lanes}) SIMD",
                runner=_make_guarded_runner(sem_fn.guards, run_hamming),
                is_capsule=False,
                guards=sem_fn.guards,
                estimated_stock_ns=stock_ns,
                estimated_native_ns=native_ns,
                hardware=self.hw,
                reason=f"Bit-parallel {self.hw.simd_u8_lanes}-lane SIMD Hamming distance",
                inlined_functions=sem_fn.inlined_functions,
                rewrites_applied=tuple(sem_fn.rewrites_applied),
            )

        # 5b. SIMD Dot Product `sum(x * y for x, y in zip(a, b))` (including helper-inlined `mul(x, y)`)
        if (
            isinstance(red.elem_expr, SemBinOp)
            and red.elem_expr.op == "*"
            and isinstance(red.elem_expr.left, SemVar)
            and isinstance(red.elem_expr.right, SemVar)
            and {red.elem_expr.left.name, red.elem_expr.right.name} == {vn0, vn1}
            and type(a_s) in (list, tuple)
            and type(b_s) in (list, tuple)
        ):
            seed_op = _eval_bound_operand(red.seed, len(sem_fn.params))
            if seed_op is not None and red.semantics in (ArithmeticSemantics.EXACT_INT, ArithmeticSemantics.BOUNDED_I64):
                n = min(len(a_s), len(b_s))
                stock_ns = 120.0 + n * (60.0 + 60.0 * len(sem_fn.inlined_functions))
                native_ns = 220.0 + n * 3.5

                def run_dot_i64(*args: Any) -> Any:
                    sv = _resolve_op(seed_op, args)
                    if type(sv) is not int:
                        return GUARD_FALLBACK
                    return core.try_dot_i64_loop(args[i0], args[i1], sv)

                return ExecutionPlan(
                    strategy="simd:dot_i64",
                    backend="precompiled:kernels",
                    complexity_before="O(n)",
                    complexity_after="O(n) native",
                    runner=_make_guarded_runner(sem_fn.guards, run_dot_i64),
                    is_capsule=False,
                    guards=sem_fn.guards,
                    estimated_stock_ns=stock_ns,
                    estimated_native_ns=native_ns,
                    hardware=self.hw,
                    reason="Interprocedural exact integer dot product",
                    inlined_functions=sem_fn.inlined_functions,
                    rewrites_applied=tuple(sem_fn.rewrites_applied),
                )
        return None

    # ------------------------------------------------------------------
    # Plan 6: O(n*k) -> O(n) Monotone-Deque Sliding Window DP
    # ------------------------------------------------------------------
    def _plan_sliding_window(
        self,
        sem_fn: SemanticFunction,
        dp: SemDP,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if dp.op not in ("sliding_window_sum", "sliding_window_max", "sliding_window_min"):
            return None
        if len(dp.inputs) != 1 or not isinstance(dp.inputs[0], SemParam) or dp.window is None:
            return None
        if not hasattr(core, "_sliding_window_i64"):
            return None
        seq_idx = dp.inputs[0].index
        k_op = _eval_bound_operand(dp.window, len(sem_fn.params))
        if k_op is None:
            return None
        seq_s = sample_args[seq_idx]
        k_s = _resolve_op(k_op, sample_args)
        if type(seq_s) not in (list, tuple) or type(k_s) is not int or k_s <= 0:
            return None

        op_code = {"sliding_window_sum": 0, "sliding_window_max": 1, "sliding_window_min": 2}[dp.op]
        n = len(seq_s)
        is_float = bool(seq_s) and type(seq_s[0]) is float
        if is_float and op_code == 0:
            # Never reassociate float sliding sums!
            return None
        stock_ns = 200.0 + max(1, n - k_s + 1) * (80.0 + k_s * 18.0)
        native_ns = 350.0 + n * 6.0

        def run_sw(*args: Any) -> Any:
            xs = args[seq_idx]
            kv = _resolve_op(k_op, args)
            if type(xs) not in (list, tuple) or type(kv) is not int or kv <= 0:
                return GUARD_FALLBACK
            if xs and type(xs[0]) is float:
                if op_code == 0:
                    return GUARD_FALLBACK
                return core._sliding_window_f64(xs, kv, op_code)
            return core._sliding_window_i64(xs, kv, op_code)

        return ExecutionPlan(
            strategy=f"dp:{dp.op}_monotone_deque",
            backend="precompiled:frontier",
            complexity_before="O(n*k)",
            complexity_after="O(n)",
            runner=_make_guarded_runner(sem_fn.guards, run_sw),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"DP monotone-deque / O(n) sliding window ({dp.op})",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 7: Range Query Batch -> Prefix Sums O(n+m) / SegTree O(n+m log n)
    # ------------------------------------------------------------------
    def _plan_range_query_batch(
        self,
        sem_fn: SemanticFunction,
        rq: SemRangeQueryBatch,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if not (isinstance(rq.source, SemParam) and isinstance(rq.queries, SemParam) and hasattr(core, "_range_queries_i64")):
            return None
        s_idx, q_idx = rq.source.index, rq.queries.index
        xs, qs = sample_args[s_idx], sample_args[q_idx]
        if type(xs) not in (list, tuple) or type(qs) not in (list, tuple):
            return None
        op_code = {"sum": 0, "min": 1, "max": 2}[rq.op]
        n, m = len(xs), len(qs)
        stock_ns = 200.0 + m * (100.0 + (n / 3.0) * 18.0)
        native_ns = 500.0 + n * 5.0 + m * (4.0 if op_code == 0 else 25.0)

        def run_rq(*args: Any) -> Any:
            return core._range_queries_i64(args[s_idx], args[q_idx], op_code)

        return ExecutionPlan(
            strategy="tree:range_sum_prefix" if op_code == 0 else f"tree:range_{rq.op}_segtree",
            backend="precompiled:scan_relational",
            complexity_before="O(n*m)",
            complexity_after="O(n + m)" if op_code == 0 else "O(n + m log n)",
            runner=_make_guarded_runner(sem_fn.guards, run_rq),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"Automatic {'prefix-sum' if op_code == 0 else 'segment-tree'} range query planner",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 8: Computational Geometry — 2D Spatial Uniform Grid Range Count
    # ------------------------------------------------------------------
    def _plan_spatial_2d(
        self,
        sem_fn: SemanticFunction,
        geom: SemGeometry,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if geom.op != "range_count_2d" or not hasattr(core, "_spatial_range_count_2d_i64"):
            return None
        if not (isinstance(geom.points, SemParam) and isinstance(geom.queries, SemParam) and geom.radius_sq is not None):
            return None
        p_idx, q_idx = geom.points.index, geom.queries.index
        r2_op = _eval_bound_operand(geom.radius_sq, len(sem_fn.params))
        if r2_op is None:
            return None
        pts, qs = sample_args[p_idx], sample_args[q_idx]
        if type(pts) not in (list, tuple) or type(qs) not in (list, tuple):
            return None
        n, m = len(pts), len(qs)
        stock_ns = 200.0 + n * m * 120.0
        native_ns = 1000.0 + n * 25.0 + m * 120.0

        def run_spatial(*args: Any) -> Any:
            r2 = _resolve_op(r2_op, args)
            if type(r2) is not int:
                return GUARD_FALLBACK
            return core._spatial_range_count_2d_i64(args[p_idx], args[q_idx], r2)

        return ExecutionPlan(
            strategy="geometry:spatial_grid_2d",
            backend="precompiled:frontier",
            complexity_before="O(n*m)",
            complexity_after="O(n log n + m * local_density)",
            runner=_make_guarded_runner(sem_fn.guards, run_spatial),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason="Uniform spatial grid 2D radius range count",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 9: Generalized Convolution -> Adaptive Direct / Sparse / Karatsuba / NTT
    # ------------------------------------------------------------------
    def _plan_convolution(
        self,
        sem_fn: SemanticFunction,
        conv: SemConvolution,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if not hasattr(core, "make_convolve_kernel"):
            return None
        mode = {"linear": 0, "correlate": 1, "cyclic": 2}.get(conv.mode)
        if mode is None:
            return None
        flags = (4 if conv.length_arg is not None else 0) | (2 if conv.empty_returns_empty else 0)
        n = len(sample_args[0])
        m = len(sample_args[1])
        stock_ns = 200.0 + n * m * (75.0 + 60.0 * len(sem_fn.inlined_functions))
        use_ntt = min(n, m) >= self.hw.ntt_crossover
        native_ns = 1000.0 + (n + m) * (25.0 if use_ntt else 8.0)

        if not sem_fn.guards.func_guards and not sem_fn.guards.cell_guards and not sem_fn.guards.class_guards:
            cap = core.make_convolve_kernel(mode, flags, 0, 5)
            if cap is not None:
                return ExecutionPlan(
                    strategy="convolution:ntt_adaptive",
                    backend="precompiled:ntt",
                    complexity_before="O(n*m)",
                    complexity_after="O((n+m) log(n+m))" if use_ntt else "O(n*m) / Sparse",
                    runner=cap,
                    is_capsule=True,
                    guards=sem_fn.guards,
                    estimated_stock_ns=stock_ns,
                    estimated_native_ns=native_ns,
                    hardware=self.hw,
                    reason="Semantic generalized convolution -> adaptive Sparse/Direct/Karatsuba/NTT/CRT",
                    inlined_functions=sem_fn.inlined_functions,
                    rewrites_applied=tuple(sem_fn.rewrites_applied),
                )

        def run_conv(*args: Any) -> Any:
            if len(args) == 2:
                return core._convolve_exact(args[0], args[1], mode, -1, 0, 5, flags)
            return core._convolve_exact(args[0], args[1], mode, args[2], 0, 5, flags)

        return ExecutionPlan(
            strategy="convolution:ntt_adaptive",
            backend="precompiled:ntt",
            complexity_before="O(n*m)",
            complexity_after="O((n+m) log(n+m))" if use_ntt else "O(n*m) / Sparse",
            runner=_make_guarded_runner(sem_fn.guards, run_conv),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason="Interprocedural generalized convolution -> adaptive NTT/CRT",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 10: Discrete Math — Subset Zeta / SOS DP Transform
    # ------------------------------------------------------------------
    def _plan_bit_parallel(
        self,
        sem_fn: SemanticFunction,
        bp: SemBitParallel,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if bp.op == "subset_zeta" and hasattr(core, "_subset_zeta_i64"):
            xs = sample_args[0]
            if type(xs) not in (list, tuple):
                return None
            n = len(xs)
            bits = max(1, (n - 1).bit_length())
            stock_ns = 200.0 + n * bits * 60.0
            native_ns = 300.0 + n * bits * 2.5

            def run_sos(a: Any) -> Any:
                return core._subset_zeta_i64(a)

            return ExecutionPlan(
                strategy="discrete:subset_zeta_sos",
                backend="precompiled:frontier",
                complexity_before="O(n log n) Python",
                complexity_after="O(n log n) unboxed butterfly",
                runner=_make_guarded_runner(sem_fn.guards, run_sos),
                is_capsule=False,
                guards=sem_fn.guards,
                estimated_stock_ns=stock_ns,
                estimated_native_ns=native_ns,
                hardware=self.hw,
                reason="Exact i64 subset zeta (SOS DP) native butterfly transform",
                inlined_functions=sem_fn.inlined_functions,
                rewrites_applied=tuple(sem_fn.rewrites_applied),
            )
        return None

    # ------------------------------------------------------------------
    # Plan 11: Bit-Parallel Myers Levenshtein Edit Distance O(n*m / 64)
    # ------------------------------------------------------------------
    def _plan_edit_distance(
        self,
        sem_fn: SemanticFunction,
        dp: SemDP,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if not hasattr(core, "_edit_distance_bytes"):
            return None
        a_s, b_s = sample_args[0], sample_args[1]
        if type(a_s) not in (str, bytes, bytearray) or type(b_s) is not type(a_s):
            return None
        n, m = len(a_s), len(b_s)
        stock_ns = 300.0 + n * m * 95.0
        native_ns = 300.0 + max(n, m) * max(1, (min(n, m) + 63) // 64) * 14.0

        def run_edit(a: Any, b: Any) -> Any:
            if type(a) is not type(b) or type(a) not in (str, bytes, bytearray):
                return GUARD_FALLBACK
            return core._edit_distance_bytes(a, b)

        return ExecutionPlan(
            strategy="bitparallel:myers_edit_distance",
            backend="precompiled:frontier",
            complexity_before="O(n*m)",
            complexity_after="O(n*m / 64) bit-parallel",
            runner=_make_guarded_runner(sem_fn.guards, run_edit),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason="Myers bit-parallel Levenshtein edit distance from unmodified 2-row DP",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 12: Helper-Backed Group-By -> Zig _groupby_i64 + distributive scaling
    # ------------------------------------------------------------------
    def _plan_groupby(
        self,
        sem_fn: SemanticFunction,
        gb: SemGroupBy,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if gb.op != "sum" or gb.val_expr is None or not hasattr(core, "_groupby_i64"):
            return None
        if not isinstance(gb.source, SemParam):
            return None
        v_name = gb.val_var_name
        poly = gb.val_expr if isinstance(gb.val_expr, SemPoly) else (expr_to_poly(gb.val_expr, {}) if self.allow_rewrites else None)
        if poly is None:
            return None
        coeffs = poly.to_univariate_coeffs(v_name, max_deg=1)
        if coeffs is None:
            return None
        bias, scale = coeffs
        if bias != 0:
            return None
        src_idx = gb.source.index
        rows_s = sample_args[src_idx]
        n = len(rows_s)
        stock_ns = 200.0 + n * (110.0 + 60.0 * len(sem_fn.inlined_functions))
        native_ns = 500.0 + n * 16.0

        def run_gb(*args: Any) -> Any:
            res = core._groupby_i64(args[src_idx], 0)
            if res is GUARD_FALLBACK:
                return GUARD_FALLBACK
            if scale != 1:
                for k in res:
                    res[k] = res[k] * scale
            return res

        return ExecutionPlan(
            strategy="relational:groupby_helper",
            backend="precompiled:scan_relational",
            complexity_before="O(n) Python + helper",
            complexity_after="O(n) native hash group-by",
            runner=_make_guarded_runner(sem_fn.guards, run_gb),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"Helper-backed group-by (scale={scale}) -> Zig hash table + distributive scaling",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )

    # ------------------------------------------------------------------
    # Plan 13: Helper-Backed Prefix Scan -> Zig _prefix_scan_i64 + distributive scaling
    # ------------------------------------------------------------------
    def _plan_prefix_scan(
        self,
        sem_fn: SemanticFunction,
        ps: SemPrefixScan,
        sample_args: tuple[Any, ...],
    ) -> ExecutionPlan | None:
        if ps.op != "sum" or ps.elem_expr is None:
            return None
        if not (hasattr(core, "_prefix_scan_affine_i64") or hasattr(core, "_prefix_scan_i64")):
            return None
        if not isinstance(ps.source, SemParam):
            return None
        v_name = ps.var_name
        poly = ps.elem_expr if isinstance(ps.elem_expr, SemPoly) else (expr_to_poly(ps.elem_expr, {}) if self.allow_rewrites else None)
        if poly is None:
            return None
        coeffs = poly.to_univariate_coeffs(v_name, max_deg=1)
        if coeffs is None:
            return None
        bias, scale = coeffs
        if not (_I64_MIN <= scale <= _I64_MAX and _I64_MIN <= bias <= _I64_MAX):
            return None
        src_idx = ps.source.index
        rows_s = sample_args[src_idx]
        n = len(rows_s)
        stock_ns = 200.0 + n * (95.0 + 60.0 * len(sem_fn.inlined_functions))
        native_ns = 350.0 + n * 7.0

        if scale == 1 and bias == 0 and hasattr(core, "_prefix_scan_i64"):
            def run_ps(*args: Any) -> Any:
                return core._prefix_scan_i64(args[src_idx], 0)
        elif hasattr(core, "_prefix_scan_affine_i64"):
            def run_ps(*args: Any) -> Any:
                return core._prefix_scan_affine_i64(args[src_idx], scale, bias)
        else:
            return None

        return ExecutionPlan(
            strategy="scan:prefix_sum_affine_native",
            backend="precompiled:frontier",
            complexity_before="O(n) Python + helper",
            complexity_after="O(n) native affine prefix scan",
            runner=_make_guarded_runner(sem_fn.guards, run_ps),
            is_capsule=False,
            guards=sem_fn.guards,
            estimated_stock_ns=stock_ns,
            estimated_native_ns=native_ns,
            hardware=self.hw,
            reason=f"Helper-backed affine prefix scan ({scale}*x + {bias}) -> Zig native kernel",
            inlined_functions=sem_fn.inlined_functions,
            rewrites_applied=tuple(sem_fn.rewrites_applied),
        )
