"""Guarded Semantic Intermediate Representation extending Epona's Tier 3 IR.

Describes *what* an unmodified Python computation accomplishes—scalar expressions,
typed arithmetic with explicit exact/float/rational/modular semantics, reductions,
maps/filters, iteration domains, indexed accesses, record & object projections,
recurrences, polynomials, set & relational operations, tensor contractions, calls,
data dependencies, observable effects, and a unified `GuardSet`—while bridging
directly into Epona's existing `IRFunction`, `MomentIR`, and native Zig kernels.
"""

from __future__ import annotations

import builtins as _builtins
import gc
import sys
import types
import weakref
from dataclasses import dataclass, field
from enum import Enum, IntFlag
from fractions import Fraction
from typing import Any

from epona.tier3.moment_ir import MomentIR
from epona.tier3.types import TypeKind

_MISSING = object()
_MONITORING_TOOLS = (0, 1, 2, 3, 4, 5)
_I64_MIN = -(1 << 63)
_I64_MAX = (1 << 63) - 1


# =============================================================================
# 1. Semantic Contracts: Arithmetic, Bounds, Ordering, Identity, Effects, Laziness
# =============================================================================


class ArithmeticSemantics(Enum):
    """Explicit arithmetic domain; rewrites must never conflate distinct domains."""

    EXACT_INT = "exact_int"          # Arbitrary-precision Python int
    BOUNDED_I64 = "bounded_i64"      # Overflow-checked signed 64-bit int -> deopt to EXACT_INT
    IEEE_F64 = "ieee_f64"            # Strict IEEE-754 double; no unrestricted reassociation
    EXACT_RATIONAL = "exact_rational"  # Exact Fraction / rational arithmetic
    MODULAR_INT = "modular_int"      # Integer arithmetic modulo fixed M
    BOOL = "bool"                    # Exact Python bool (subclass of int, distinct identity)
    UNKNOWN = "unknown"


class FloatOrder(Enum):
    """Floating-point evaluation ordering contract."""

    STRICT_LEFT_TO_RIGHT = "strict_ltr"  # Must preserve exact IEEE-754 left-to-right order
    EXACT_COMPENSATED = "compensated"    # Exact rational / dyadic compensated summation (e.g. fsum/_ss)
    NOT_APPLICABLE = "na"                # Non-float computation


class IdentityContract(Enum):
    """Object identity (`is`) requirements on results and intermediates."""

    VALUE_ONLY = "value_only"          # Fresh value boxing permitted (e.g. new arithmetic int)
    PRESERVE_INPUT = "preserve_input"  # Must return exact original PyObject* (e.g. min/max/lookup)
    FRESH_BOXED = "fresh_boxed"        # Must not alias or mutate a live float/container


class IterationOrder(Enum):
    ORDERED = "ordered"                      # Must visit elements in exact sequence order
    COMMUTATIVE_EXACT = "commutative_exact"  # Exact int/set commutative reduction; order-independent
    UNORDERED = "unordered"


class Laziness(Enum):
    EAGER = "eager"
    IMMEDIATELY_CONSUMED = "immediately_consumed"  # Generator/map consumed once in-place
    ESCAPING_LAZY = "escaping_lazy"                # Escapes caller; must preserve lazy protocol


class AliasKind(Enum):
    FRESH_LOCAL = "fresh_local"      # Locally allocated, non-escaping container
    READONLY_PARAM = "readonly_param"  # Parameter read-only; no aliasing mutation
    MAY_ALIAS = "may_alias"          # May alias caller-visible state
    MUTATED_EXTERNAL = "mutated_external"


class EffectMask(IntFlag):
    """Bitmask of observable effects for expressions, loops, and interprocedural summaries."""

    PURE = 0
    READS_ARG = 1 << 0
    READS_GLOBAL = 1 << 1
    READS_CLOSURE = 1 << 2
    ALLOCATES_LOCAL = 1 << 3
    MAY_RAISE_ARITH = 1 << 4   # ZeroDivisionError, OverflowError, ValueError (math domain)
    MAY_RAISE_INDEX = 1 << 5   # IndexError, KeyError, AttributeError
    MAY_RAISE_TYPE = 1 << 6    # TypeError on unsupported operand types
    MUTATES_LOCAL = 1 << 7     # Mutates fresh non-escaping local list/dict
    MUTATES_EXTERNAL = 1 << 8  # Mutates caller-visible object/global/closure
    OBSERVABLE_IO = 1 << 9     # Print, I/O, callbacks, arbitrary user __dunder__
    UNKNOWN = 1 << 10

    @property
    def is_side_effect_free(self) -> bool:
        """True if executing or eliding has no external mutation or observable I/O."""
        return not bool(self & (EffectMask.MUTATES_EXTERNAL | EffectMask.OBSERVABLE_IO | EffectMask.UNKNOWN))

    @property
    def is_pure_arithmetic(self) -> bool:
        return not bool(
            self & (EffectMask.MUTATES_LOCAL | EffectMask.MUTATES_EXTERNAL | EffectMask.OBSERVABLE_IO | EffectMask.UNKNOWN)
        )


@dataclass(frozen=True, slots=True)
class IntBounds:
    """Sound interval bounds [lo, hi] (None denotes unbounded)."""

    lo: int | None = None
    hi: int | None = None

    @staticmethod
    def exact(v: int) -> IntBounds:
        return IntBounds(v, v)

    @staticmethod
    def i64() -> IntBounds:
        return IntBounds(_I64_MIN, _I64_MAX)

    @staticmethod
    def unbounded() -> IntBounds:
        return IntBounds(None, None)

    def fits_i64(self) -> bool:
        return self.lo is not None and self.hi is not None and _I64_MIN <= self.lo and self.hi <= _I64_MAX

    def fits_i256(self) -> bool:
        lim = (1 << 255) - 1
        return self.lo is not None and self.hi is not None and -lim - 1 <= self.lo and self.hi <= lim

    def add(self, other: IntBounds) -> IntBounds:
        lo = None if (self.lo is None or other.lo is None) else self.lo + other.lo
        hi = None if (self.hi is None or other.hi is None) else self.hi + other.hi
        return IntBounds(lo, hi)

    def sub(self, other: IntBounds) -> IntBounds:
        lo = None if (self.lo is None or other.hi is None) else self.lo - other.hi
        hi = None if (self.hi is None or other.lo is None) else self.hi - other.lo
        return IntBounds(lo, hi)

    def mul(self, other: IntBounds) -> IntBounds:
        if None in (self.lo, self.hi, other.lo, other.hi):
            return IntBounds.unbounded()
        products = (
            self.lo * other.lo,
            self.lo * other.hi,
            self.hi * other.lo,
            self.hi * other.hi,
        )
        return IntBounds(min(products), max(products))

    def neg(self) -> IntBounds:
        lo = None if self.hi is None else -self.hi
        hi = None if self.lo is None else -self.lo
        return IntBounds(lo, hi)

    def join(self, other: IntBounds) -> IntBounds:
        lo = None if (self.lo is None or other.lo is None) else min(self.lo, other.lo)
        hi = None if (self.hi is None or other.hi is None) else max(self.hi, other.hi)
        return IntBounds(lo, hi)


@dataclass(frozen=True, slots=True)
class SemanticBudget:
    """Hard bounds ensuring compilation time and memory stay strictly bounded."""

    max_nodes: int = 256
    max_depth: int = 12
    max_inline_calls: int = 8
    max_inline_depth: int = 3
    max_inline_bytecode: int = 192
    max_rewrite_steps: int = 64
    max_egraph_nodes: int = 192
    max_poly_degree: int = 3
    max_poly_terms: int = 24
    max_compile_ms: float = 15.0


# =============================================================================
# 2. Unified GuardSet (Compiles to eval_hook.c watchers + runtime validator)
# =============================================================================


@dataclass(frozen=True, slots=True)
class FuncGuard:
    """Full semantic guard for a resolved Python helper function or method."""

    func_ref: weakref.ReferenceType  # weakref to FunctionType (avoids retaining dead functions)
    code: types.CodeType
    globals_dict: dict[str, Any]
    defaults: tuple[Any, ...] | None
    kwdefaults_items: tuple[tuple[str, Any], ...] | None
    closure_cells: tuple[tuple[Any, Any], ...]  # ((cell_obj, expected_val), ...)

    @staticmethod
    def from_function(fn: types.FunctionType) -> FuncGuard:
        cells = ()
        if fn.__closure__:
            items = []
            for cell in fn.__closure__:
                try:
                    val = cell.cell_contents
                except ValueError:
                    val = _MISSING
                items.append((cell, val))
            cells = tuple(items)
        kw = tuple(fn.__kwdefaults__.items()) if fn.__kwdefaults__ else None
        return FuncGuard(
            func_ref=weakref.ref(fn),
            code=fn.__code__,
            globals_dict=fn.__globals__,
            defaults=fn.__defaults__,
            kwdefaults_items=kw,
            closure_cells=cells,
        )

    def is_valid(self) -> bool:
        fn = self.func_ref()
        if fn is None:
            return False
        if fn.__code__ is not self.code or fn.__globals__ is not self.globals_dict:
            return False
        if fn.__defaults__ is not self.defaults:
            return False
        if self.kwdefaults_items is None:
            if fn.__kwdefaults__ is not None:
                return False
        else:
            kw = fn.__kwdefaults__
            if kw is None or len(kw) != len(self.kwdefaults_items):
                return False
            for k, v in self.kwdefaults_items:
                if kw.get(k, _MISSING) is not v:
                    return False
        for cell, expected in self.closure_cells:
            try:
                cur = cell.cell_contents
            except ValueError:
                cur = _MISSING
            if cur is not expected:
                return False
        return True


class _WeakExpected:
    """Weakly holds a guarded FunctionType so rebound/deleted helpers can be garbage-collected."""

    __slots__ = ("ref",)

    def __init__(self, fn: types.FunctionType) -> None:
        self.ref = weakref.ref(fn)

    def matches(self, cur: Any) -> bool:
        target = self.ref()
        return target is not None and cur is target


@dataclass(frozen=True, slots=True)
class ClassMethodGuard:
    """Guards receiver class MRO / method identity against class mutation (weakref-safe)."""

    cls_ref: weakref.ReferenceType
    attr_name: str
    func_guard: FuncGuard

    @staticmethod
    def from_method(cls: type, attr_name: str, fn: types.FunctionType) -> ClassMethodGuard:
        return ClassMethodGuard(
            cls_ref=weakref.ref(cls),
            attr_name=attr_name,
            func_guard=FuncGuard.from_function(fn),
        )

    def is_valid(self) -> bool:
        cls = self.cls_ref()
        expected = self.func_guard.func_ref()
        if cls is None or expected is None:
            return False
        # Inspect MRO __dict__ directly without triggering custom __getattr__/__getattribute__.
        for base in cls.__mro__:
            d = base.__dict__
            if self.attr_name in d:
                cur = d[self.attr_name]
                if isinstance(cur, staticmethod):
                    cur = cur.__func__
                if cur is not expected:
                    return False
                return self.func_guard.is_valid()
        return False


class GuardSet:
    """Unified, composable guard set shared across semantic analysis, rewrites, and backends.

    Tracks:
    - Argument exact types and element representation codes
    - Global dict bindings (owner_dict, key, expected_value_or_MISSING)
    - Builtin bindings (canonical builtin identity)
    - Function guards (identity, __code__, __globals__, __defaults__, __kwdefaults__, __closure__)
    - Closure cell value guards
    - Class / method MRO mutation guards and instance-dict shadowing guards
    - Monitored code objects (for sys.monitoring / generator tracing) and GC callback guards
    """

    __slots__ = (
        "arg_types",
        "elem_kinds",
        "global_bindings",
        "builtin_names",
        "func_guards",
        "cell_guards",
        "class_guards",
        "instance_method_checks",
        "watched_types",
        "watched_codes",
        "check_gc",
    )

    def __init__(self) -> None:
        self.arg_types: tuple[type | None, ...] = ()
        self.elem_kinds: tuple[int, ...] = ()
        # (dict_obj, key, expected) where expected is _MISSING or _WeakExpected for FunctionType
        self.global_bindings: list[tuple[dict[str, Any], str, Any]] = []
        self.builtin_names: set[str] = set()
        self.func_guards: list[FuncGuard] = []
        self.cell_guards: list[tuple[Any, Any]] = []
        self.class_guards: list[ClassMethodGuard] = []
        self.instance_method_checks: list[tuple[int, type, str]] = []
        self.watched_types: list[type] = []
        self.watched_codes: list[types.CodeType] = []
        self.check_gc: bool = False

    def watch_global(self, owner: dict[str, Any], key: str, expected: Any) -> None:
        stored = _WeakExpected(expected) if type(expected) is types.FunctionType else expected
        for d, k, e in self.global_bindings:
            if d is owner and k == key:
                if isinstance(e, _WeakExpected):
                    if not e.matches(expected):
                        raise ValueError(f"conflicting global guard for {key!r}")
                    return
                if e is not expected:
                    raise ValueError(f"conflicting global guard for {key!r}")
                return
        self.global_bindings.append((owner, key, stored))

    def watch_global_absent(self, owner: dict[str, Any], key: str) -> None:
        self.watch_global(owner, key, _MISSING)

    def watch_builtin(self, name: str, namespace: dict[str, Any], builtin_ns: dict[str, Any]) -> bool:
        """Verify canonical CPython builtin and record guards in both namespaces."""
        if name in namespace:
            val = namespace[name]
            if not _is_canonical_builtin(name, val):
                return False
            self.watch_global(namespace, name, val)
        else:
            val = builtin_ns.get(name, _MISSING)
            if val is _MISSING or not _is_canonical_builtin(name, val):
                return False
            self.watch_global_absent(namespace, name)
            self.watch_global(builtin_ns, name, val)
        self.builtin_names.add(name)
        return True

    def watch_function(self, fn: types.FunctionType) -> FuncGuard:
        fg = FuncGuard.from_function(fn)
        self.func_guards.append(fg)
        if fn.__code__ not in self.watched_codes:
            self.watched_codes.append(fn.__code__)
        return fg

    def watch_class_method(self, cls: type, attr_name: str, fn: types.FunctionType) -> ClassMethodGuard:
        cg = ClassMethodGuard.from_method(cls, attr_name, fn)
        self.class_guards.append(cg)
        if cls not in self.watched_types:
            self.watched_types.append(cls)
        if fn.__code__ not in self.watched_codes:
            self.watched_codes.append(fn.__code__)
        return cg

    def watch_instance_method(self, param_idx: int, cls: type, attr_name: str) -> None:
        item = (param_idx, cls, attr_name)
        if item not in self.instance_method_checks:
            self.instance_method_checks.append(item)

    def watch_cell(self, cell: Any, expected: Any) -> None:
        for c, e in self.cell_guards:
            if c is cell:
                if e is not expected:
                    raise ValueError("conflicting cell guard")
                return
        self.cell_guards.append((cell, expected))

    def merge(self, other: GuardSet) -> None:
        for d, k, e in other.global_bindings:
            val = e.ref() if isinstance(e, _WeakExpected) else e
            if isinstance(e, _WeakExpected) and val is None:
                continue
            self.watch_global(d, k, val)
        self.builtin_names.update(other.builtin_names)
        for fg in other.func_guards:
            self.func_guards.append(fg)
        for c, e in other.cell_guards:
            self.watch_cell(c, e)
        for cg in other.class_guards:
            self.class_guards.append(cg)
        for im in other.instance_method_checks:
            if im not in self.instance_method_checks:
                self.instance_method_checks.append(im)
        for t in other.watched_types:
            if t not in self.watched_types:
                self.watched_types.append(t)
        for c in other.watched_codes:
            if c not in self.watched_codes:
                self.watched_codes.append(c)
        self.check_gc = self.check_gc or other.check_gc

    def is_valid(self) -> bool:
        if self.check_gc and gc.callbacks:
            return False
        for d, k, expected in self.global_bindings:
            if expected is _MISSING:
                if k in d:
                    return False
            elif isinstance(expected, _WeakExpected):
                if not expected.matches(d.get(k, _MISSING)):
                    return False
            else:
                if d.get(k, _MISSING) is not expected:
                    return False
        for cell, expected in self.cell_guards:
            try:
                cur = cell.cell_contents
            except ValueError:
                cur = _MISSING
            if cur is not expected:
                return False
        for fg in self.func_guards:
            if not fg.is_valid():
                return False
        for cg in self.class_guards:
            if not cg.is_valid():
                return False
        if self.watched_codes and sys.version_info >= (3, 12):
            mon = sys.monitoring
            for tool in _MONITORING_TOOLS:
                if mon.get_tool(tool) is not None:
                    for code in self.watched_codes:
                        if mon.get_local_events(tool, code):
                            return False
        return True

    def watched_global_keys_for(self, namespace: dict[str, Any]) -> tuple[str, ...]:
        keys = []
        for d, k, _ in self.global_bindings:
            if d is namespace and k not in keys:
                keys.append(k)
        return tuple(keys)

    def to_c_dependencies(self, primary_globals: dict[str, Any], primary_builtins: dict[str, Any]) -> tuple[tuple[Any, Any, Any], ...]:
        """Convert into eval_hook.c `compile_dep_vec` dependency tuples where possible."""
        deps: list[tuple[Any, Any, Any]] = []
        for d, k, expected in self.global_bindings:
            if isinstance(expected, _WeakExpected):
                expected = expected.ref()
                if expected is None:
                    continue
            if expected is not _MISSING and d is not primary_globals and d is not primary_builtins:
                deps.append((d, k, expected))
        for cell, expected in self.cell_guards:
            if expected is not _MISSING:
                deps.append((cell, None, expected))
        for fg in self.func_guards:
            fn = fg.func_ref()
            if fn is not None:
                deps.append((fn, None, fg.code))
        return tuple(deps)


def _is_canonical_builtin(name: str, value: Any) -> bool:
    expected = getattr(_builtins, name, _MISSING)
    return expected is not _MISSING and value is expected


# =============================================================================
# 3. Semantic Expressions (Canonical Immutable Value DAG)
# =============================================================================


class SemExpr:
    """Base class for immutable semantic expression nodes."""

    __slots__ = ("semantics", "bounds", "effects", "identity")

    def __init__(
        self,
        semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN,
        bounds: IntBounds | None = None,
        effects: EffectMask = EffectMask.PURE,
        identity: IdentityContract = IdentityContract.VALUE_ONLY,
    ) -> None:
        self.semantics = semantics
        self.bounds = bounds if bounds is not None else IntBounds.unbounded()
        self.effects = effects
        self.identity = identity


@dataclass(frozen=True, slots=True)
class SemConst(SemExpr):
    value: Any
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY

    @staticmethod
    def make(value: Any) -> SemConst:
        tp = type(value)
        if tp is bool:
            return SemConst(value, ArithmeticSemantics.BOOL, IntBounds.exact(int(value)))
        if tp is int:
            b = IntBounds.exact(value)
            sem = ArithmeticSemantics.BOUNDED_I64 if b.fits_i64() else ArithmeticSemantics.EXACT_INT
            return SemConst(value, sem, b)
        if tp is float:
            return SemConst(value, ArithmeticSemantics.IEEE_F64)
        if tp is Fraction:
            return SemConst(value, ArithmeticSemantics.EXACT_RATIONAL)
        return SemConst(value, ArithmeticSemantics.UNKNOWN)


@dataclass(frozen=True, slots=True)
class SemParam(SemExpr):
    index: int
    name: str
    ty: TypeKind = TypeKind.UNKNOWN
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.READS_ARG
    identity: IdentityContract = IdentityContract.PRESERVE_INPUT


@dataclass(frozen=True, slots=True)
class SemVar(SemExpr):
    """Bound iteration variable (loop induction variable, element variable, or query variable)."""

    name: str
    domain_id: int
    role: str = "elem"  # "index" | "elem" | "key" | "value" | "weight" | "query" | "row"
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.PRESERVE_INPUT


@dataclass(frozen=True, slots=True)
class SemBinOp(SemExpr):
    op: str  # "+", "-", "*", "/", "//", "%", "**", "&", "|", "^", "<<", ">>"
    left: SemExpr
    right: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY
    float_order: FloatOrder = FloatOrder.NOT_APPLICABLE
    modulus: int | None = None


@dataclass(frozen=True, slots=True)
class SemUnaryOp(SemExpr):
    op: str  # "neg", "pos", "invert", "not", "abs", "math_sqrt", ...
    operand: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY


@dataclass(frozen=True, slots=True)
class SemCompare(SemExpr):
    op: str  # "<", "<=", "==", "!=", ">", ">=", "is", "is not", "in", "not in"
    left: SemExpr
    right: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.BOOL
    bounds: IntBounds = field(default_factory=lambda: IntBounds(0, 1))
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY


@dataclass(frozen=True, slots=True)
class SemSelect(SemExpr):
    cond: SemExpr
    when_true: SemExpr
    when_false: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY


@dataclass(frozen=True, slots=True)
class SemSubscript(SemExpr):
    base: SemExpr
    index: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.MAY_RAISE_INDEX
    identity: IdentityContract = IdentityContract.PRESERVE_INPUT


@dataclass(frozen=True, slots=True)
class SemFieldAccess(SemExpr):
    """Constant record subscript path (dict/tuple) or object attribute chain."""

    base: SemExpr
    path: tuple[str | int, ...]
    is_attr: bool = False
    receiver_type: type | None = None
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.MAY_RAISE_INDEX
    identity: IdentityContract = IdentityContract.PRESERVE_INPUT


@dataclass(frozen=True, slots=True)
class SemCall(SemExpr):
    """Function, builtin, or method call node (prior to or surviving guarded inlining)."""

    callee_name: str
    args: tuple[SemExpr, ...]
    resolved_fn: Any = None
    receiver: SemExpr | None = None
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.UNKNOWN
    identity: IdentityContract = IdentityContract.VALUE_ONLY


@dataclass(frozen=True, slots=True)
class SemSetOp(SemExpr):
    """Set algebra operation (`&`, `|`, `^`, `-`, `isdisjoint`, `issubset`, `issuperset`)."""

    op: str  # "intersection", "union", "symdiff", "diff", "isdisjoint", "issubset", "issuperset"
    left: SemExpr
    right: SemExpr
    cardinality_only: bool = False
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY


@dataclass(frozen=True, slots=True)
class SemPoly(SemExpr):
    """Canonical exact multivariate polynomial sum_{m} c_m * prod_{v in m} v^{e_v}.

    Monomials are sorted tuples of `(var_key, power)` with `power >= 1`.
    Converts directly to Epona's `MomentIR` (degree <= 2 in `(v, q)`) and
    `math_wide.zig` Faulhaber plans (degree <= 3 in `i`).
    """

    terms: tuple[tuple[tuple[tuple[str, int], ...], int | Fraction], ...]
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT
    bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    effects: EffectMask = EffectMask.PURE
    identity: IdentityContract = IdentityContract.VALUE_ONLY

    def degree(self) -> int:
        if not self.terms:
            return 0
        return max((sum(p for _, p in mon) for mon, _ in self.terms), default=0)

    def variables(self) -> tuple[str, ...]:
        vs: set[str] = set()
        for mon, _ in self.terms:
            for name, _ in mon:
                vs.add(name)
        return tuple(sorted(vs))

    def to_univariate_coeffs(self, var_name: str, max_deg: int = 3) -> tuple[int, ...] | None:
        """Return (c0, c1, ..., c_{max_deg}) if exact integer polynomial in `var_name` only."""
        out = [0] * (max_deg + 1)
        for mon, coeff in self.terms:
            if isinstance(coeff, Fraction):
                if coeff.denominator != 1:
                    return None
                coeff = int(coeff.numerator)
            if not mon:
                out[0] += coeff
            elif len(mon) == 1 and mon[0][0] == var_name and mon[0][1] <= max_deg:
                out[mon[0][1]] += coeff
            else:
                return None
        return tuple(out)

    def to_moment_projection(self, v_name: str, q_name: str | None = None) -> tuple[int, int, int, int, int, int] | None:
        """Convert exact degree <= 2 polynomial into MomentIR basis `(1, v, q, v^2, v*q, q^2)`."""
        # Basis indices: 0->1, 1->v, 2->q, 3->v^2, 4->v*q, 5->q^2
        coeffs = [0, 0, 0, 0, 0, 0]
        for mon, c in self.terms:
            if isinstance(c, Fraction):
                if c.denominator != 1:
                    return None
                c = int(c.numerator)
            if not mon:
                coeffs[0] += c
                continue
            d = dict(mon)
            dv = d.pop(v_name, 0)
            dq = d.pop(q_name, 0) if q_name is not None else 0
            if d or dv + dq > 2:
                return None
            idx = {(0, 0): 0, (1, 0): 1, (0, 1): 2, (2, 0): 3, (1, 1): 4, (0, 2): 5}[(dv, dq)]
            coeffs[idx] += c
        if any(not (_I64_MIN <= x <= _I64_MAX) for x in coeffs):
            return None
        return tuple(coeffs)  # type: ignore[return-value]


# =============================================================================
# 4. Iteration Domains & High-Level Semantic Operations
# =============================================================================


@dataclass(frozen=True, slots=True)
class IterationDomain:
    """Explicit iteration domain over ranges, sequences, zips, enumerates, or dict views."""

    domain_id: int
    kind: str  # "range" | "seq" | "zip" | "enumerate" | "dict_keys" | "dict_values" | "triangular"
    sources: tuple[SemExpr, ...]
    start: SemExpr | None = None
    stop: SemExpr | None = None
    step: SemExpr | None = None
    var_names: tuple[str, ...] = ("x",)
    order: IterationOrder = IterationOrder.ORDERED


@dataclass(frozen=True, slots=True)
class SemReduction:
    """Reduction `seed (+) fold_{x in domain, pred(x)} elem_expr(x)`."""

    op: str  # "add" | "mul" | "min" | "max" | "bitxor" | "bitand" | "bitor" | "count" | "any" | "all"
    domain: IterationDomain
    elem_expr: SemExpr
    predicate: SemExpr | None = None
    seed: SemExpr = field(default_factory=lambda: SemConst.make(0))
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT
    float_order: FloatOrder = FloatOrder.NOT_APPLICABLE
    laziness: Laziness = Laziness.EAGER
    finish_op: str | None = None  # e.g. "sqrt", "tuple", "div_len"
    effects: EffectMask = EffectMask.PURE


@dataclass(frozen=True, slots=True)
class SemMapFilter:
    """Map/filter over an iteration domain, producing a list/tuple/set/dict or fused stream."""

    domain: IterationDomain
    elem_expr: SemExpr
    predicate: SemExpr | None = None
    key_expr: SemExpr | None = None  # For dict comprehensions
    container: str = "list"          # "list" | "tuple" | "set" | "dict" | "generator"
    laziness: Laziness = Laziness.EAGER
    effects: EffectMask = EffectMask.ALLOCATES_LOCAL


@dataclass(frozen=True, slots=True)
class SemNestedBatch:
    """Two-domain nested reduction/query batch `[Reduction(inner(q)) for q in outer]`."""

    outer_domain: IterationDomain
    inner: SemReduction | SemSetOp | SemExpr
    container: str = "list"  # "list" | "scalar_sum"
    effects: EffectMask = EffectMask.ALLOCATES_LOCAL


@dataclass(frozen=True, slots=True)
class SemConvolution:
    """Exact polynomial/sequence convolution or cross-correlation."""

    mode: str  # "linear" | "correlate" | "cyclic" | "truncated"
    left: SemExpr
    right: SemExpr
    length_arg: SemExpr | None = None
    empty_returns_empty: bool = False
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT
    effects: EffectMask = EffectMask.ALLOCATES_LOCAL


@dataclass(frozen=True, slots=True)
class SemPrefixScan:
    """Prefix scan (`prefix_sum`, `prefix_max`, `prefix_min`)."""

    op: str  # "sum" | "max_first" | "max_last" | "min_first" | "min_last"
    source: SemExpr
    elem_expr: SemExpr | None = None
    var_name: str = "x"
    identity: IdentityContract = IdentityContract.VALUE_ONLY
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT


@dataclass(frozen=True, slots=True)
class SemRangeQueryBatch:
    """Batch of slice reductions `[op(xs[lo:hi]) for lo, hi in qs]`."""

    op: str  # "sum" | "min" | "max"
    source: SemExpr
    queries: SemExpr
    semantics: ArithmeticSemantics = ArithmeticSemantics.EXACT_INT


@dataclass(frozen=True, slots=True)
class SemGroupBy:
    """Relational group-by aggregation (`sum` / `count` / `moment`)."""

    op: str  # "sum" | "sum_ref" | "count" | "quadratic"
    source: SemExpr
    key_expr: SemExpr
    val_expr: SemExpr | None = None
    val_var_name: str = "v"
    predicate: SemExpr | None = None
    preserve_insertion_order: bool = True


@dataclass(frozen=True, slots=True)
class SemRecurrence:
    """Linear recurrence of order <= 2: `(a, b) <- (c00*a + c01*b + d0, c10*a + c11*b + d1)`."""

    init_a: SemExpr
    init_b: SemExpr
    matrix: tuple[int, int, int, int]  # (c00, c01, c10, c11)
    bias: tuple[int, int] = (0, 0)
    trips: SemExpr = field(default_factory=lambda: SemConst.make(0))
    return_which: int = 0  # 0 -> a, 1 -> b
    modulus: SemExpr | None = None


@dataclass(frozen=True, slots=True)
class SemTensorContraction:
    """Einstein-style or nested-loop tensor contraction / batched bilinear product."""

    operands: tuple[SemExpr, ...]
    input_indices: tuple[tuple[str, ...], ...]
    output_indices: tuple[str, ...]
    semantics: ArithmeticSemantics = ArithmeticSemantics.IEEE_F64


@dataclass(frozen=True, slots=True)
class SemBitParallel:
    """Bit-parallel sequence/text/predicate computation (edit distance, Hamming, popcount, mask filter)."""

    op: str  # "hamming" | "edit_distance" | "byte_match_count" | "bitset_filter" | "subset_zeta"
    operands: tuple[SemExpr, ...]
    alphabet_bits: int = 8


@dataclass(frozen=True, slots=True)
class SemGeometry:
    """Spatial / computational geometry query (2D/kD range search, nearest neighbor, bbox overlap)."""

    op: str  # "range_count_2d" | "nearest_neighbor_2d" | "bbox_intersections" | "dominance_count"
    points: SemExpr
    queries: SemExpr | None = None
    radius_sq: SemExpr | None = None


@dataclass(frozen=True, slots=True)
class SemDP:
    """Structured dynamic programming recurrence (monotone queue / sliding window / prefix-suffix / knapsack)."""

    op: str  # "sliding_window_max" | "sliding_window_min" | "sliding_window_sum" | "prefix_suffix_prod" | "knapsack_01"
    inputs: tuple[SemExpr, ...]
    window: SemExpr | None = None


SemBody = (
    SemExpr
    | SemReduction
    | SemMapFilter
    | SemNestedBatch
    | SemConvolution
    | SemPrefixScan
    | SemRangeQueryBatch
    | SemGroupBy
    | SemRecurrence
    | SemTensorContraction
    | SemBitParallel
    | SemGeometry
    | SemDP
)


# =============================================================================
# 5. SemanticFunction: Complete Function Unit with Guards, Effects & Bridges
# =============================================================================


@dataclass(slots=True)
class EffectSummary:
    """Interprocedural summary for a single Python function."""

    code: types.CodeType
    effects: EffectMask
    return_semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    return_bounds: IntBounds = field(default_factory=IntBounds.unbounded)
    identity: IdentityContract = IdentityContract.VALUE_ONLY
    alias_kind: AliasKind = AliasKind.READONLY_PARAM
    is_inlineable: bool = False
    body_expr: SemExpr | None = None
    param_names: tuple[str, ...] = ()
    guards: GuardSet = field(default_factory=GuardSet)
    callees: tuple[str, ...] = ()


@dataclass(slots=True)
class SemanticFunction:
    """Complete guarded semantic representation of a Python function."""

    qualname: str
    code: types.CodeType
    params: tuple[SemParam, ...]
    body: SemBody
    guards: GuardSet
    effects: EffectMask = EffectMask.PURE
    semantics: ArithmeticSemantics = ArithmeticSemantics.UNKNOWN
    identity: IdentityContract = IdentityContract.VALUE_ONLY
    inlined_functions: tuple[str, ...] = ()
    rewrites_applied: list[str] = field(default_factory=list)
    moment_ir: MomentIR | None = None

    def describe(self) -> dict[str, Any]:
        return {
            "qualname": self.qualname,
            "body_kind": type(self.body).__name__,
            "semantics": self.semantics.value,
            "effects": self.effects.name or str(int(self.effects)),
            "identity": self.identity.value,
            "inlined_functions": list(self.inlined_functions),
            "rewrites_applied": list(self.rewrites_applied),
            "num_func_guards": len(self.guards.func_guards),
            "num_global_guards": len(self.guards.global_bindings),
            "num_class_guards": len(self.guards.class_guards),
        }
