"""Bytecode-witness recognition for prefix scans, tree range queries,
associative monoid reductions, relational group-by aggregation, and fused materialization.

Extends existing Tier 3 structural recognition without introducing a separate compiler.
Every matched function is proven by exact normalized bytecode signature comparison against
a compiler-generated witness and guarded on builtin/global epochs and exact sequence/int types.
"""

from __future__ import annotations

import types
from dataclasses import dataclass

from epona.native_loader import core
from epona.tier3.bytecode_frontend import normalize_bytecode
from epona.tier3.prepared import _original_builtin
from epona.tier3.reductions import _signature


@dataclass(frozen=True)
class ScanRelPlan:
    strategy: str
    kind: int   # 0=prefix_scan, 1=range_queries, 2=monoid, 3=groupby, 4=filter_map, 5=zip_affine
    op: int
    p0: int = 0
    p1: int = 0
    p2: int = 0
    watched_globals: tuple[str, ...] = ()
    guard_types: tuple[type, ...] = ()


def _verify_source(code: types.CodeType, params: str, body: str) -> bool:
    expected = _signature(code)
    has_doc = bool(code.co_consts) and type(code.co_consts[0]) is str
    doc = f'    {code.co_consts[0]!r}\n' if has_doc else ""
    source = f"def region({params}):\n{doc}{body}"
    try:
        consts = compile(source, "<epona scan_rel>", "exec", dont_inherit=True).co_consts
    except SyntaxError:
        return False
    witness = next((c for c in consts if type(c) is types.CodeType), None)
    if witness is None:
        return False
    return _signature(witness) == expected


def _builtins_valid(names: tuple[str, ...], namespace: dict, builtin_namespace: dict) -> bool:
    if not names:
        return True
    if (len(namespace) + len(builtin_namespace) > 8192
            or any(type(k) is not str for d in (namespace, builtin_namespace) for k in d)):
        return False
    for name in names:
        val = namespace.get(name, builtin_namespace.get(name))
        if not _original_builtin(name, val):
            return False
    return True


def _extract_i64_literals(code: types.CodeType) -> list[int]:
    vals: list[int] = []
    for ins in normalize_bytecode(code):
        if ins.opname in ("LOAD_CONST", "LOAD_SMALL_INT") and type(ins.argval) is int:
            v = ins.argval
            if -(1 << 62) <= v <= (1 << 62) and v not in vals:
                vals.append(v)
    return vals


def _extract_cmp_ops(code: types.CodeType) -> list[str]:
    ops: list[str] = []
    for ins in normalize_bytecode(code):
        if ins.opname == "COMPARE_OP":
            raw = ins.argval if isinstance(ins.argval, str) else ins.argrepr
            if isinstance(raw, str):
                op = raw.strip()
                if op.startswith("bool(") and op.endswith(")"):
                    op = op[5:-1]
                if op in (">", ">=", "<", "<=", "==", "!=") and op not in ops:
                    ops.append(op)
    return ops


_CMP_CODE = {">": 1, ">=": 2, "<": 3, "<=": 4, "==": 5, "!=": 6}


def _seq_guard_types(args: tuple) -> tuple[type, ...] | None:
    tps = tuple(type(a) for a in args)
    if any(t not in (list, tuple) for t in tps):
        return None
    return tps


def _match_prefix_scan(code: types.CodeType, guard_types: tuple[type, ...]) -> ScanRelPlan | None:
    if code.co_argcount != 1 or code.co_names != ("append",):
        return None
    # Prefix sum
    for body in (
        "    out = []\n    acc = 0\n    for x in xs:\n        acc += x\n        out.append(acc)\n    return out",
        "    out = []\n    acc = 0\n    for x in xs:\n        acc = acc + x\n        out.append(acc)\n    return out",
        "    acc = 0\n    out = []\n    for x in xs:\n        acc += x\n        out.append(acc)\n    return out",
        "    acc = 0\n    out = []\n    for x in xs:\n        acc = acc + x\n        out.append(acc)\n    return out",
    ):
        if _verify_source(code, "xs", body):
            return ScanRelPlan("prefix_sum", kind=0, op=0, guard_types=guard_types)
    # Prefix max / min: distinguish strict (first-tie) vs non-strict (last-tie)
    for op_code, sym, cmp_s in ((1, "prefix_max_first", ">"), (3, "prefix_max_last", ">="),
                                (2, "prefix_min_first", "<"), (4, "prefix_min_last", "<=")):
        for body in (
            f"    out = []\n    acc = xs[0]\n    for x in xs:\n        if x {cmp_s} acc:\n            acc = x\n        out.append(acc)\n    return out",
            f"    if not xs:\n        return []\n    out = []\n    acc = xs[0]\n    for x in xs:\n        if x {cmp_s} acc:\n            acc = x\n        out.append(acc)\n    return out",
            f"    acc = xs[0]\n    out = []\n    for x in xs:\n        if x {cmp_s} acc:\n            acc = x\n        out.append(acc)\n    return out",
        ):
            if _verify_source(code, "xs", body):
                return ScanRelPlan(sym, kind=0, op=op_code, guard_types=guard_types)
    return None


def _match_range_queries(
    code: types.CodeType,
    namespace: dict,
    builtin_namespace: dict,
    guard_types: tuple[type, ...],
) -> ScanRelPlan | None:
    if code.co_argcount != 2:
        return None
    names = set(code.co_names)
    for fn_name, op_code, strat in (("sum", 0, "range_sum_prefix"),
                                    ("min", 1, "range_min_segtree"),
                                    ("max", 2, "range_max_segtree")):
        if names == {fn_name}:
            for body in (
                f"    return [{fn_name}(xs[lo:hi]) for lo, hi in qs]",
                f"    return [{fn_name}(xs[q[0]:q[1]]) for q in qs]",
            ):
                if _verify_source(code, "xs, qs", body):
                    if not _builtins_valid((fn_name,), namespace, builtin_namespace):
                        return None
                    return ScanRelPlan(
                        strat, kind=1, op=op_code,
                        watched_globals=(fn_name,), guard_types=guard_types,
                    )
        elif names == {fn_name, "append"}:
            for body in (
                f"    out = []\n    for lo, hi in qs:\n        out.append({fn_name}(xs[lo:hi]))\n    return out",
                f"    out = []\n    for q in qs:\n        out.append({fn_name}(xs[q[0]:q[1]]))\n    return out",
            ):
                if _verify_source(code, "xs, qs", body):
                    if not _builtins_valid((fn_name,), namespace, builtin_namespace):
                        return None
                    return ScanRelPlan(
                        strat, kind=1, op=op_code,
                        watched_globals=(fn_name,), guard_types=guard_types,
                    )
    return None


def _match_monoid(code: types.CodeType, guard_types: tuple[type, ...]) -> ScanRelPlan | None:
    if code.co_argcount != 1 or code.co_names != ():
        return None
    for op_code, strat, init_val, op_sym in ((0, "monoid_prod", 1, "*"), (1, "monoid_xor", 0, "^")):
        for body in (
            f"    acc = {init_val}\n    for x in xs:\n        acc {op_sym}= x\n    return acc",
            f"    acc = {init_val}\n    for x in xs:\n        acc = acc {op_sym} x\n    return acc",
        ):
            if _verify_source(code, "xs", body):
                return ScanRelPlan(strat, kind=2, op=op_code, guard_types=guard_types)
    return None


def _match_groupby(code: types.CodeType, guard_types: tuple[type, ...]) -> ScanRelPlan | None:
    if code.co_argcount != 1 or code.co_names not in (("get",), ()):
        return None
    # Group-by sum (0 + v form: preserves exact first key_obj; sums are newly boxed)
    for body in (
        "    out = {}\n    for k, v in rows:\n        out[k] = out.get(k, 0) + v\n    return out",
        "    out = {}\n    for row in rows:\n        k = row[0]\n        out[k] = out.get(k, 0) + row[1]\n    return out",
    ):
        if _verify_source(code, "rows", body):
            return ScanRelPlan("groupby_sum", kind=3, op=0, guard_types=guard_types)
    # Group-by sum (if/else form: preserves exact first key_obj AND exact singleton value PyObject*)
    if _verify_source(
        code,
        "rows",
        "    out = {}\n    for k, v in rows:\n        if k in out:\n            out[k] += v\n        else:\n            out[k] = v\n    return out",
    ):
        return ScanRelPlan("groupby_sum_ref", kind=3, op=2, guard_types=guard_types)
    # Group-by count: sequence of k (preserves exact first key_obj)
    for body in (
        "    out = {}\n    for k in xs:\n        out[k] = out.get(k, 0) + 1\n    return out",
        "    out = {}\n    for k in xs:\n        if k in out:\n            out[k] += 1\n        else:\n            out[k] = 1\n    return out",
    ):
        if _verify_source(code, "xs", body):
            return ScanRelPlan("groupby_count", kind=3, op=1, guard_types=guard_types)
    return None


def _match_fused_filter_map(code: types.CodeType, guard_types: tuple[type, ...]) -> ScanRelPlan | None:
    if code.co_argcount != 1 or code.co_names != ():
        return None
    lits = _extract_i64_literals(code)
    cmps = _extract_cmp_ops(code)
    if len(lits) > 4 or len(cmps) > 1:
        return None

    # Filtered cases: [expr for x in xs if x <cmp> t]
    if len(cmps) == 1:
        cmp_s = cmps[0]
        cmp_code = _CMP_CODE[cmp_s]
        for t in lits:
            # Pure identity filter: `[x for x in xs if x <cmp> t]` -> flag 0x100 preserves exact PyObject*!
            if _verify_source(code, "xs", f"    return [x for x in xs if x {cmp_s} {t}]"):
                return ScanRelPlan("fused_filter_ref", kind=4, op=cmp_code | 0x100, p0=1, p1=0, p2=t, guard_types=guard_types)
            # Single-literal affine: [a * x for ...], [x * a for ...], [x + b for ...], [x - b for ...]
            for a in lits:
                for expr, scale, bias in (
                    (f"{a} * x", a, 0),
                    (f"x * {a}", a, 0),
                    (f"x + {a}", 1, a),
                    (f"x - {a}", 1, -a),
                ):
                    if _verify_source(code, "xs", f"    return [{expr} for x in xs if x {cmp_s} {t}]"):
                        return ScanRelPlan("fused_filter_map", kind=4, op=cmp_code, p0=scale, p1=bias, p2=t, guard_types=guard_types)
                for b in lits:
                    for expr, scale, bias in (
                        (f"{a} * x + {b}", a, b),
                        (f"x * {a} + {b}", a, b),
                        (f"{a} * x - {b}", a, -b),
                        (f"x * {a} - {b}", a, -b),
                        (f"{b} + {a} * x", a, b),
                    ):
                        if _verify_source(code, "xs", f"    return [{expr} for x in xs if x {cmp_s} {t}]"):
                            return ScanRelPlan("fused_filter_map", kind=4, op=cmp_code, p0=scale, p1=bias, p2=t, guard_types=guard_types)
        return None

    # Unfiltered affine map: [a * x + b for x in xs]
    for a in lits:
        for expr, scale, bias in (
            (f"{a} * x", a, 0),
            (f"x * {a}", a, 0),
            (f"x + {a}", 1, a),
            (f"x - {a}", 1, -a),
        ):
            if _verify_source(code, "xs", f"    return [{expr} for x in xs]"):
                return ScanRelPlan("fused_affine_map", kind=4, op=0, p0=scale, p1=bias, p2=0, guard_types=guard_types)
        for b in lits:
            for expr, scale, bias in (
                (f"{a} * x + {b}", a, b),
                (f"x * {a} + {b}", a, b),
                (f"{a} * x - {b}", a, -b),
                (f"x * {a} - {b}", a, -b),
            ):
                if _verify_source(code, "xs", f"    return [{expr} for x in xs]"):
                    return ScanRelPlan("fused_affine_map", kind=4, op=0, p0=scale, p1=bias, p2=0, guard_types=guard_types)
    return None


def _match_fused_zip_affine(
    code: types.CodeType,
    namespace: dict,
    builtin_namespace: dict,
    guard_types: tuple[type, ...],
) -> ScanRelPlan | None:
    if code.co_argcount != 2 or code.co_names != ("zip",):
        return None
    lits = _extract_i64_literals(code)
    if len(lits) > 4:
        return None
    candidates: list[tuple[str, int, int, int]] = [
        ("x + y", 1, 1, 0),
        ("x - y", 1, -1, 0),
    ]
    for a in lits:
        candidates.append((f"{a} * x + y", a, 1, 0))
        candidates.append((f"x + {a} * y", 1, a, 0))
        for b in lits:
            candidates.append((f"{a} * x + {b} * y", a, b, 0))
            candidates.append((f"{a} * x - {b} * y", a, -b, 0))
            for c in lits:
                candidates.append((f"{a} * x + {b} * y + {c}", a, b, c))
                candidates.append((f"{a} * x - {b} * y + {c}", a, -b, c))
                candidates.append((f"{a} * x + {b} * y - {c}", a, b, -c))
    for expr, a, b, c in candidates:
        if _verify_source(code, "xs, ys", f"    return [{expr} for x, y in zip(xs, ys)]"):
            if not _builtins_valid(("zip",), namespace, builtin_namespace):
                return None
            return ScanRelPlan(
                "fused_zip_affine", kind=5, op=0, p0=a, p1=b, p2=c,
                watched_globals=("zip",), guard_types=guard_types,
            )
    return None


def match_scan_relational(
    code: types.CodeType,
    args: tuple,
    namespace: dict,
    builtin_namespace: dict,
) -> ScanRelPlan | None:
    if (code.co_freevars or code.co_cellvars or code.co_kwonlyargcount
            or code.co_flags & 0x3ac or len(code.co_code) > 256
            or type(namespace) is not dict or type(builtin_namespace) is not dict):
        return None
    if code.co_argcount != len(args) or code.co_argcount not in (1, 2):
        return None
    guard_types = _seq_guard_types(args)
    if guard_types is None:
        return None

    # Profitability floor: avoid attaching on tiny sequences (<= 32 elements)
    # unless total range-query work is nontrivial.
    if len(args) == 1:
        if len(args[0]) < 32:
            return None
        names = code.co_names
        if names == ("append",):
            return _match_prefix_scan(code, guard_types)
        if names == ("get",):
            return _match_groupby(code, guard_types)
        if names == ():
            return (
                _match_groupby(code, guard_types)
                or _match_monoid(code, guard_types)
                or _match_fused_filter_map(code, guard_types)
            )
        return None

    # 2-arg families: range queries and fused zip-affine
    n, m = len(args[0]), len(args[1])
    if n < 32 or m < 16:
        return None
    names = set(code.co_names)
    if names == {"zip"}:
        return _match_fused_zip_affine(code, namespace, builtin_namespace, guard_types)
    if names & {"sum", "min", "max"}:
        return _match_range_queries(code, namespace, builtin_namespace, guard_types)
    return None


def make_scan_relational_capsule(plan: ScanRelPlan):
    if not hasattr(core, "make_scan_rel_kernel"):
        return None
    return core.make_scan_rel_kernel(plan.kind, plan.op, plan.p0, plan.p1, plan.p2)
