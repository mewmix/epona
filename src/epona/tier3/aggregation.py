"""Complete-region recognition for exact, factorized sums over two domains."""

from __future__ import annotations

from typing import NamedTuple

from epona.native_loader import GUARD_FALLBACK, core, hook
from epona.tier3.moments import polynomial
from epona.tier3.reductions import bindings_valid, pending, reduction, sum_expression, verify


# Ordered as in native/aggregate.h. A sum of literal ones is a count.
_OPERATIONS = ("==", "<", "<=", ">", ">=", "lo <= key < hi", "*", "+", "quadratic", "partition")
_PAIRS, _COUNT, _SCALAR = 1, 2, 4


class Plan(NamedTuple):
    inner: int
    op: int
    flags: int
    child: object = None
    coefficients: tuple[int, ...] = ()

    @property
    def strategy(self):
        if self.op == 0:
            return "hash"
        if self.op == 9:
            return "partition"
        if self.coefficients:
            return "moments"
        return "prefix" if self.op <= 5 else "factor"


def match_aggregate(code, args, namespace, builtin_namespace):
    if (not hasattr(core, "_aggregate_region") or not hasattr(hook, "_aggregate_provider")
            or len(args) != 2 or code.co_argcount != 2
            or any(type(arg) is not list and type(arg) is not tuple for arg in args)
            or any(name not in ("sum", "append", "abs", "min", "max") for name in code.co_names)):
        return None
    parts = reduction(code, namespace, builtin_namespace)
    if parts is None:
        return None
    outer, body, child = parts
    domains = [outer[i-1] for i, inst in enumerate(outer) if inst.opname == "GET_ITER" and i]
    if (len(domains) != 2 or any(d.opname != "LOAD_FAST" for d in domains)
            or {d.arg for d in domains} != {0, 1}):
        return None
    inner = domains[1].arg
    pair = body[0].opname == "UNPACK_SEQUENCE"
    key = "key" if pair else "v"
    row = "key, v" if pair else "v"
    flags = _PAIRS if pair else 0
    compares = [(i, ins.argval) for i, ins in enumerate(body) if ins.opname == "COMPARE_OP"]
    query = "q"
    update = ""
    coefficients = ()
    if "sum" not in code.co_names:
        if len(body) < 5 or body[-2].argrepr not in ("+", "+="):
            return None
        update = "total += " if body[-2].argrepr == "+=" else "total = total + "
        body = body[:-2]
    if (compares and not pair and len(compares) == 1 and child
            and compares[0][1] in _OPERATIONS[1:5]
            and (body[-1].opname not in ("LOAD_CONST", "LOAD_FAST") or
                 any(i.opname == "JUMP_FORWARD" for i in body))):
        result = polynomial(body[1:], body[0].argval)
        if not result:
            return None
        coefficients, expr, predicate = result
        op = 9 if len(coefficients) == 20 else 8
    elif compares:
        expr = "v"
        if body[-1].opname == "LOAD_CONST":
            flags |= _COUNT
            expr = "1"
        if len(compares) == 2:
            query, op, predicate = "lo, hi", 5, f"lo <= {key} < hi"
            # Closure slots are sorted by name. Preserve the captured order.
            if child and child.co_freevars and next(
                    (i.argval for i in body if i.opname == "LOAD_DEREF"), None) == child.co_freevars[0]:
                query, predicate = "a, b", f"a <= {key} < b"
        else:
            pos, symbol = compares[0]
            if pos < 2 or symbol not in _OPERATIONS[:5]:
                return None
            op = _OPERATIONS.index(symbol)
            # A predicate written query-first reverses the range direction.
            if body[pos-2].argval == body[1 if pair else 0].argval:
                predicate = f"{key} {symbol} q"
            else:
                predicate = f"q {symbol} {key}"
                op = (0, 3, 4, 1, 2)[op]
    else:
        if pair or body[0].opname != "STORE_FAST":
            return None
        term = body[2 if update else 1:]
        result = polynomial(term, body[0].argval)
        if result is None:
            return None
        coefficients, expr, predicate = result
        # Keep the cheaper SIMD-only plans even after algebraic cancellation.
        if coefficients == (0, 0, 0, 0, 1, 0):
            op, coefficients = _OPERATIONS.index("*"), ()
        elif coefficients == (0, 1, 1, 0, 0, 0):
            op, coefficients = _OPERATIONS.index("+"), ()
        else:
            op = 9 if len(coefficients) == 20 else 8
        predicate = ""
    domain = f"{row} in rows"
    if "sum" not in code.co_names and "append" not in code.co_names:
        if predicate:
            return None
        flags |= _SCALAR
        source = (f"    total = 0\n    for q in queries:\n        for {domain}:\n"
                  f"            {update}{expr}\n    return total")
    elif "sum" in code.co_names:
        term = sum_expression(expr, domain + (f" if {predicate}" if predicate else ""), child)
        if "append" in code.co_names:
            source = (f"    out = []\n    for {query} in queries:\n"
                      f"        out.append({term})\n    return out")
        else:
            source = f"    return [{term} for {query} in queries]"
    else:
        step = update + expr
        if predicate:
            step = f"if {predicate}:\n                {step}"
        source = (f"    out = []\n    for {query} in queries:\n        total = 0\n"
                  f"        for {domain}:\n            {step}\n        out.append(total)\n    return out")
    if (verify(code, ("rows, queries", "queries, rows")[inner], source)
            and bindings_valid(code, namespace, builtin_namespace)):
        return Plan(inner, op, flags, child, coefficients)
    return None


def aggregate_runner(plan):
    provider = hook._aggregate_provider()
    inner, op, flags, child, coefficients = plan

    def run(a, b):
        if pending(child):
            return GUARD_FALLBACK
        if inner:
            a, b = b, a
        if coefficients:
            return core._aggregate_region(provider, a, b, op, flags, coefficients)
        return core._aggregate_region(provider, a, b, op, flags)

    return run


def describe_aggregate(plan, args):
    inner, op, flags, child, coefficients = plan
    cost = hook._aggregate_cost(args[inner], args[1 - inner], op)
    report = dict(dispatch_mode="python", operation="count" if flags & _COUNT else "sum",
                  inner_argument=inner, expression=_OPERATIONS[op], representation=plan.strategy)
    if coefficients:
        report["coefficients"] = coefficients
    if cost:
        prepare, stock = cost
        report.update(estimated_preparation_ns=prepare, estimated_stock_ns=stock)
        if prepare < 0.65 * stock:
            return {**report, "dispatch_mode": "precompiled:indexed-aggregation",
                    "native_backend": "Zig", "reason": "Complete batch subject to per-call snapshot guards"}
    return {**report, "reason": "Batch size or preparation cost declined indexing"}
