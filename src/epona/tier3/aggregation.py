"""Complete-region recognition for exact, factorized sums over two domains."""

from __future__ import annotations

from typing import NamedTuple

from epona.native_loader import GUARD_FALLBACK, core, hook
from epona.tier3.reductions import bindings_valid, pending, reduction, sum_expression, verify


# Ordered as in native/aggregate.h. A sum of literal ones is a count.
_OPERATIONS = ("==", "<", "<=", ">", ">=", "lo <= key < hi", "*", "+", "quadratic")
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
        if self.coefficients:
            return "moments"
        return "prefix" if self.op <= 5 else "factor"


# Order shared with Projection.project in native/aggregation.zig.
_BASIS = ((0, 0), (1, 0), (0, 1), (2, 0), (1, 1), (0, 2))


def _multiply(left, right):
    result = [0] * len(_BASIS)
    for (i, j), a in zip(_BASIS, left):
        if not a:
            continue
        for (k, l), b in zip(_BASIS, right):
            if not b:
                continue
            if i + j + k + l > 2:
                return None
            result[_BASIS.index((i + k, j + l))] += a * b
    return tuple(result)


def _quadratic(instructions, inner_name):
    """Evaluate a bounded bytecode expression over Z[v,q], keeping its witness."""
    if not 1 <= len(instructions) <= 24:
        return None
    stack = []
    for ins in instructions:
        if ins.opname in ("LOAD_FAST", "LOAD_DEREF"):
            # The final whole-region comparison verifies every variable slot.
            if ins.argval == inner_name:
                value, text = (0, 1, 0, 0, 0, 0), "v"
            else:
                value, text = (0, 0, 1, 0, 0, 0), "q"
        elif ins.opname == "LOAD_CONST" and type(ins.argval) is int:
            value, text = (ins.argval, 0, 0, 0, 0, 0), str(ins.argval)
        elif ins.opname == "UNARY_NEGATIVE" and stack:
            poly, operand = stack.pop()
            value, text = tuple(-x for x in poly), f"(-{operand})"
        elif ins.opname == "BINARY_OP" and len(stack) >= 2:
            right, y = stack.pop()
            left, x = stack.pop()
            op = ins.argrepr
            if op == "+":
                value = tuple(a + b for a, b in zip(left, right))
            elif op == "-":
                value = tuple(a - b for a, b in zip(left, right))
            elif op == "*" or (op == "**" and y == "2"):
                value = _multiply(left, left if op == "**" else right)
            else:
                return None
            text = f"({x} {op} {y})"
        else:
            return None
        if value is None or any(c < -(1 << 63) or c >= 1 << 63 for c in value):
            return None
        stack.append((value, text))
    return stack[0] if len(stack) == 1 else None


def match_aggregate(code, args, namespace, builtin_namespace):
    if (not hasattr(core, "_aggregate_region") or not hasattr(hook, "_aggregate_provider")
            or len(args) != 2 or code.co_argcount != 2
            or any(type(arg) is not list and type(arg) is not tuple for arg in args)
            or code.co_names not in ((), ("sum",), ("append",), ("append", "sum"))):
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
    if compares:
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
        result = _quadratic(term, body[0].argval)
        if result is None:
            return None
        coefficients, expr = result
        # Keep the cheaper SIMD-only plans even after algebraic cancellation.
        if coefficients == (0, 0, 0, 0, 1, 0):
            op, coefficients = _OPERATIONS.index("*"), ()
        elif coefficients == (0, 1, 1, 0, 0, 0):
            op, coefficients = _OPERATIONS.index("+"), ()
        else:
            op = _OPERATIONS.index("quadratic")
        predicate = ""
    domain = f"{row} in rows"
    if not code.co_names:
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
