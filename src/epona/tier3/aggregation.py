"""Complete-region recognition for exact, factorized sums over two domains."""

from __future__ import annotations

import dis
import sys
import types
from functools import lru_cache
from typing import NamedTuple

from epona.native_loader import GUARD_FALLBACK, core, hook
from epona.tier3.prepared import _original_builtin, collection_pending, region_signature


# Ordered as in native/aggregate.h. A sum of literal ones is a count.
_OPERATIONS = ("==", "<", "<=", ">", ">=", "lo <= key < hi", "*", "+")
_PAIRS, _COUNT, _SCALAR = 1, 2, 4


class Plan(NamedTuple):
    inner: int
    op: int
    flags: int

    @property
    def strategy(self):
        if self.op == 0:
            return "hash"
        return "prefix" if self.op <= 5 else "factor"


@lru_cache(maxsize=32)
def _patterns(form, comparisons, unpack):
    """Compile only bounded, runtime-owned templates on this interpreter."""
    patterns = {}
    for op, symbol in enumerate(_OPERATIONS):
        if comparisons != (2 if op == 5 else int(op < 5)):
            continue
        pair = unpack - int(op == 5)
        if pair not in (0, 1) or (op >= 6 and pair):
            continue
        key = "key" if pair else "v"
        row = "key, v" if pair else "v"
        query = "lo, hi" if op == 5 else "q"
        if op < 6:
            condition = f"{key} {symbol} q" if op < 5 else f"lo <= {key} < hi"
            expressions = ("v", "1")
        else:
            condition = ""
            expressions = (f"q {symbol} v", f"v {symbol} q")
        for expr in expressions:
            flags = pair | (_COUNT if expr == "1" else 0)
            if form == "sum":
                where = f" if {condition}" if condition else ""
                body = f"    return [sum([{expr} for {row} in rows{where}]) for {query} in queries]"
            elif form == "append":
                update = f"total += {expr}"
                if condition:
                    update = f"if {condition}:\n                {update}"
                body = (f"    out = []\n    for {query} in queries:\n        total = 0\n"
                        f"        for {row} in rows:\n            {update}\n"
                        f"        out.append(total)\n    return out")
            elif op >= 6:
                flags |= _SCALAR
                body = (f"    total = 0\n    for q in queries:\n        for v in rows:\n"
                        f"            total += {expr}\n    return total")
            else:
                continue
            for inner, args in enumerate(("rows, queries", "queries, rows")):
                namespace = {}
                exec(f"def region({args}):\n{body}", namespace)
                patterns[region_signature(namespace["region"].__code__)] = Plan(inner, op, flags)
    return patterns


def match_aggregate(code, args, namespace, builtin_namespace):
    if (not hasattr(core, "_aggregate_region") or not hasattr(hook, "_aggregate_provider")
            or code.co_freevars or code.co_cellvars or code.co_kwonlyargcount or code.co_flags & 0x3AC
            or len(args) != 2 or code.co_argcount != 2 or len(code.co_code) > 512 or len(code.co_consts) > 3
            or type(namespace) is not dict or type(builtin_namespace) is not dict
            or any(type(arg) is not list and type(arg) is not tuple for arg in args)
            or any(type(name) is not str for name in code.co_names)
            or any(c is not None and type(c) is not int for c in code.co_consts)
            or code.co_names not in ((), ("sum",), ("append",))):
        return None
    ops = code.co_code[::2]
    if ops.count(dis.opmap["FOR_ITER"]) != 2:
        return None
    form = code.co_names[0] if code.co_names else "scalar"
    if form == "sum" and sys.version_info < (3, 12):
        return None
    templates = _patterns(form, ops.count(dis.opmap["COMPARE_OP"]), ops.count(dis.opmap["UNPACK_SEQUENCE"]))
    plan = templates.get(region_signature(code))
    if plan is None:
        return None
    if form == "sum":
        if any(type(key) is not str for d in (namespace, builtin_namespace) for key in d):
            return None
        binding = namespace.get("sum", builtin_namespace.get("sum"))
        if not _original_builtin("sum", binding):
            return None
    return plan


def aggregate_runner(plan):
    provider = hook._aggregate_provider()
    inner, op, flags = plan

    def run(a, b):
        if collection_pending():
            return GUARD_FALLBACK
        if inner:
            a, b = b, a
        return core._aggregate_region(provider, a, b, op, flags)

    return run


def describe_aggregate(plan, args):
    inner, op, flags = plan
    cost = hook._aggregate_cost(args[inner], args[1 - inner], op)
    report = dict(dispatch_mode="python", operation="count" if flags & _COUNT else "sum",
                  inner_argument=inner, expression=_OPERATIONS[op], representation=plan.strategy)
    if cost:
        prepare, stock = cost
        report.update(estimated_preparation_ns=prepare, estimated_stock_ns=stock)
        if prepare < 0.65 * stock:
            return {**report, "dispatch_mode": "precompiled:indexed-aggregation",
                    "native_backend": "Zig", "reason": "Complete batch subject to per-call snapshot guards"}
    return {**report, "reason": "Batch size or preparation cost declined indexing"}
