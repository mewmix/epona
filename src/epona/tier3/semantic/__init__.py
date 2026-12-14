"""Epona Guarded Semantic IR, Interprocedural Analysis, Bounded Rewriting, and Algorithm Planner.

Single entry point `optimize_semantic(code, sample_args, f_globals, f_builtins, ...)`
used by `Tier3Pipeline` and `analyze_callable`.
"""

from __future__ import annotations

import types
from typing import Any

from epona.tier3.semantic.frontend import lift_to_semantic_ir
from epona.tier3.semantic.interproc import InterproceduralAnalyzer
from epona.tier3.semantic.ir import (
    ArithmeticSemantics,
    EffectMask,
    EffectSummary,
    FloatOrder,
    GuardSet,
    IdentityContract,
    IntBounds,
    IterationDomain,
    SemanticBudget,
    SemanticFunction,
)
from epona.tier3.semantic.planner import ExecutionPlan, HardwareProfile, SemanticPlanner, get_hardware_profile
from epona.tier3.semantic.rewriter import REWRITE_CATALOG, RewriteRuleSpec, SemanticRewriter, expr_to_poly


def optimize_semantic(
    code: types.CodeType,
    sample_args: tuple[Any, ...],
    f_globals: dict[str, Any],
    f_builtins: dict[str, Any],
    funcobj: types.FunctionType | None = None,
    *,
    enable_rewrites: bool = True,
    enable_incremental: bool = False,
    budget: SemanticBudget | None = None,
) -> tuple[SemanticFunction, ExecutionPlan] | None:
    """Lift -> interprocedurally inline -> algebraically rewrite -> cost/hardware plan."""
    b = budget or SemanticBudget()
    sem_fn = lift_to_semantic_ir(code, sample_args, f_globals, f_builtins, funcobj=funcobj, budget=b)
    if sem_fn is None:
        return None
    if enable_rewrites:
        rewriter = SemanticRewriter(b)
        sem_fn = rewriter.rewrite_function(sem_fn)
    planner = SemanticPlanner(enable_incremental=enable_incremental, allow_rewrites=enable_rewrites)
    plan = planner.plan(sem_fn, sample_args)
    if plan is None:
        return None
    if plan.moment_ir is not None:
        sem_fn.moment_ir = plan.moment_ir
    return sem_fn, plan


__all__ = [
    "ArithmeticSemantics",
    "EffectMask",
    "EffectSummary",
    "ExecutionPlan",
    "FloatOrder",
    "GuardSet",
    "HardwareProfile",
    "IdentityContract",
    "IntBounds",
    "InterproceduralAnalyzer",
    "IterationDomain",
    "REWRITE_CATALOG",
    "RewriteRuleSpec",
    "SemanticBudget",
    "SemanticFunction",
    "SemanticPlanner",
    "SemanticRewriter",
    "expr_to_poly",
    "get_hardware_profile",
    "lift_to_semantic_ir",
    "optimize_semantic",
]
