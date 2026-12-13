"""Complete-region recognition for exact, factorized sums over two domains."""

from __future__ import annotations

from types import CodeType

from epona.native_loader import GUARD_FALLBACK, core, hook
from epona.tier3.reductions import bindings_valid, pending, reduction, sum_expression, verify


# Ordered as in native/aggregate.h. A sum of literal ones is a count.
_OPERATIONS = ("==", "<", "<=", ">", ">=", "lo <= key < hi", "*", "+", "quadratic", "partition", "vector",
               "pair distance", "inversions", "closed overlap", "grouped quadratic", "semi", "anti")
_PAIRS, _COUNT, _SCALAR, _ZIP = 1, 2, 4, 8
_SINGLE, _DELTA, _FIELD = 16, 32, 64


class Plan:
    __slots__ = ("inner", "op", "flags", "child", "moments", "field", "finish", "equal")

    def __init__(self, inner: int, op: int, flags: int, child=None, moments=None,
                 field=(), finish=None, equal=False):
        self.inner = inner
        self.op = op
        self.flags = flags
        self.child = child
        self.moments = moments
        self.field = field
        self.finish = finish
        self.equal = equal

    @property
    def coefficients(self):
        if self.moments:
            return self.moments.lower()
        return (0, 0, 0, 1, -2, 1) if self.op == 8 else ()

    @property
    def batch_guard(self):
        if self.flags & _SINGLE:
            return -5 if self.flags & (_ZIP | _DELTA) else -4 if self.inner else -3
        if self.op in (11, 12):
            return -2
        return 64 + self.op if self.flags & _ZIP else 1 + 2 * self.op + self.inner

    @property
    def strategy(self):
        if self.op == 0 or self.op >= 14:
            return "hash"
        if self.op >= 11:
            return "order"
        if self.op == 9:
            return "partition"
        if self.moments or self.op == 8:
            return "moments"
        return "prefix" if self.op <= 5 else "factor"


def polynomial(*args, **kwargs):
    from epona.tier3.moments import polynomial as normalize
    return normalize(*args, **kwargs)


def _vector(term, first, second):
    from epona.tier3.ir import MomentIR

    # Two independent projections, verified together against the original slots.
    if not term or term[-1].argrepr != "+" or len(term) > 32:
        return None
    for i in range(1, len(term)-1):
        a = polynomial(term[:i], first)
        if not a or a[0].cuts:
            continue
        b = polynomial(term[i:-1], second)
        if b and not b[0].cuts:
            moments = MomentIR(a[0].projections + b[0].projections, (), False, False)
            return moments, f"({a[1]} + {b[1].replace('v', 'u').replace('q', 'r')})"
    return None


def _select_projection(moments):
    if moments.grouped:
        return 14, moments
    if moments.cuts:
        return 9, moments
    if len(moments.projections) > 1:
        return 10, moments
    # Keep the cheaper SIMD-only plans even after algebraic cancellation.
    if not moments.weighted:
        if moments.projections[0] == (0, 0, 0, 0, 1, 0):
            return _OPERATIONS.index("*"), None
        if moments.projections[0] == (0, 1, 1, 0, 0, 0):
            return _OPERATIONS.index("+"), None
    return 8, moments


def match_aggregate(code, args, namespace, builtin_namespace):
    if (not hasattr(core, "_aggregate_region") or not hasattr(hook, "_aggregate_provider")
            or len(args) not in (1, 2, 3) or code.co_argcount != len(args)
            or any(name not in ("sum", "append", "abs", "min", "max", "zip", "len", "range", "ValueError", "enumerate") for name in code.co_names)):
        return None
    if ("sum" in code.co_names and len(args) <= 2 and
            (len(args) == 1 or "zip" in code.co_names or type(args[0]) is type or
             any(type(c) is str or type(c) is CodeType and
                 any(type(k) is str for k in c.co_consts) for c in code.co_consts))):
        from epona.tier3.lifting import lift_sum
        lifted = lift_sum(code, args, namespace, builtin_namespace)
        if lifted is not None:
            return lifted
    if any(type(arg) is not list and type(arg) is not tuple for arg in args):
        return None
    if len(args) == 1 and code.co_names[:2] != ("range", "len"):
        return None
    parts = reduction(code, namespace, builtin_namespace)
    if parts is None:
        return None
    outer, body, child = parts
    if not body:
        return None
    if len(args) == 1:
        distance = "abs" in code.co_names
        step = ("total += abs(xs[j] - xs[i])" if distance else
                "if xs[i] > xs[j]:\n                total += 1")
        source = ("    total = 0\n    for i in range(len(xs)):\n"
                  f"        for j in range(i+1, len(xs)):\n            {step}\n    return total")
        if verify(code, "xs", source) and bindings_valid(code, namespace, builtin_namespace):
            return Plan(0, 11 if distance else 12, _SCALAR)
        return None
    if child and len(args) == 2 and any(i.opname == "CONTAINS_OP" for i in body):
        contains = next(i for i in body if i.opname == "CONTAINS_OP")
        condition = "not in" if contains.arg else "in"
        source = f"    return sum(1 for q in queries if q {condition} rows)"
        if verify(code, "rows, queries", source) and bindings_valid(code, namespace, builtin_namespace):
            return Plan(0, 16 if contains.arg else 15, _COUNT | _SCALAR, child)
        return None
    # GET_ITER is duplicated in 3.13 and can be absent in 3.15.
    # The first argument load proposes the outer domain. The full witness
    # below still proves both iterator sources, order and capture slots.
    zipped = len(args) == 3
    if zipped:
        if not child or "zip" not in code.co_names:
            return None
        inner = 0
    else:
        first = next((i.arg for i in outer if i.opname == "LOAD_FAST" and i.arg in (0, 1)), None)
        if first is None:
            return None
        inner = 1 - first
    pair = body[0].opname == "UNPACK_SEQUENCE"
    key = "key" if pair else "v"
    row = "key, v" if pair else "v"
    flags = _PAIRS if pair else 0
    compares = [(i, ins.argval) for i, ins in enumerate(body) if ins.opname == "COMPARE_OP"]
    query = "q"
    update = ""
    moments = None
    if "sum" not in code.co_names:
        if len(body) < 5 or body[-2].argrepr not in ("+", "+="):
            return None
        update = "total += " if body[-2].argrepr == "+=" else "total = total + "
        body = body[:-2]
    if zipped and (compares or not pair):
        return None
    if pair and child and len(child.co_freevars) == 2 and compares == [(5, "==")]:
        start = next((i+1 for i, ins in enumerate(body) if ins.opname == "JUMP_BACKWARD"), 7)
        result = polynomial(body[start:], body[2].argval, grouped=True)
        if not result or result[0].cuts:
            return None
        moments, expr, _ = result
        target = "a" if body[4].argval == child.co_freevars[0] else "z"
        query, predicate = f"{target}, q", f"key == {target}"
    elif pair and child and len(compares) == 2 and all(op == "<=" for _, op in compares):
        row, query = "a, b", "lo, hi"
        predicate, expr = "a <= hi and lo <= b", "1"
        flags, op = _PAIRS | _COUNT, 13
        if body[0].arg == 3:
            row, expr, flags = "a, b, w", "w", _PAIRS
    elif pair and not compares:
        if not child or len(body) < 6 or body[0].arg != 2:
            return None
        first, second = body[1].argval, body[2].argval
        term = body[3:]
        if len(child.co_freevars) == 2 and not zipped:
            result = _vector(term, first, second)
            if not result:
                return None
            moments, expr = result
            row, query = "v, u", "q, r"
        else:
            if term[-1].argrepr != "*" or term[0].argval != second:
                return None
            result = polynomial(term[1:-1], first, weighted=True)
            if not result or result[2]:
                return None
            moments, text, _ = result
            row, expr = "v, w", f"w * {text}"
            flags = _ZIP if zipped else _PAIRS
        predicate = ""
    elif (compares and not pair and len(compares) == 1 and child
            and compares[0][1] in _OPERATIONS[1:5]
            and (body[-1].opname not in ("LOAD_CONST", "LOAD_FAST") or
                 any(i.opname == "JUMP_FORWARD" for i in body))):
        result = polynomial(body[1:], body[0].argval)
        if not result:
            return None
        moments, expr, predicate = result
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
        # The compiler witness below verifies the operands and exact slots.
        # The common binary and squared-difference forms need no symbolic stack.
        if len(term) in (3, 5) and term[0].opname in ("LOAD_FAST", "LOAD_DEREF") and (
                term[1].opname in ("LOAD_FAST", "LOAD_DEREF")) and (
                (term[0].argval == body[0].argval) != (term[1].argval == body[0].argval)) and (
                (len(term) == 3 and term[2].argrepr in ("+", "*")) or
                (len(term) == 5 and term[2].argrepr == "-" and term[3].argval == 2 and
                 term[4].argrepr == "**")):
            a, b = ("v", "q") if term[0].argval == body[0].argval else ("q", "v")
            op = 8 if len(term) == 5 else _OPERATIONS.index(term[2].argrepr)
            expr = f"({a} {term[2].argrepr} {b})" + (" ** 2" if op == 8 else "")
            predicate = ""
        else:
            result = polynomial(term, body[0].argval)
            if result is None:
                return None
            moments, expr, predicate = result
    if moments:
        op, moments = _select_projection(moments)
    domain = f"{row} in zip(rows, weights)" if zipped else f"{row} in rows"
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
    parameters = "rows, weights, queries" if zipped else ("rows, queries", "queries, rows")[inner]
    if (verify(code, parameters, source)
            and bindings_valid(code, namespace, builtin_namespace)):
        return Plan(inner, op, flags, child, moments)
    return None


def aggregate_runner(plan):
    provider = hook._aggregate_provider()
    inner, op, flags = plan.inner, plan.op, plan.flags
    child, moments = plan.child, plan.moments
    coefficients = plan.coefficients

    if flags & _SINGLE:
        def single(*args):
            if pending(child):
                return GUARD_FALLBACK
            if type(args[inner]) is range and not plan.field and not flags & (_PAIRS | _ZIP | _DELTA):
                rows = args[inner]
                value = core.try_poly_range_sum(rows.start, rows.stop, rows.step, 0, 0,
                                                coefficients[3], coefficients[1], coefficients[0])
            elif flags & (_ZIP | _DELTA):
                if plan.equal and len(args[0]) != len(args[1]):
                    return GUARD_FALLBACK
                value = core._aggregate_region(provider, args[0], (), op, flags, coefficients, args[1])
            else:
                value = core._aggregate_region(provider, args[inner], plan.field, op, flags, coefficients)
            if value is GUARD_FALLBACK:
                return value
            if plan.finish == "tuple":
                return (value,)
            if plan.finish == "sqrt":
                return value ** 0.5
            return value
        return single

    if plan.batch_guard == -2:
        def triangular(rows):
            if pending(child):
                return GUARD_FALLBACK
            return core._aggregate_region(provider, rows, rows, op, flags)
        return triangular

    if flags & _ZIP:
        def zipped(rows, weights, queries):
            if pending(child):
                return GUARD_FALLBACK
            return core._aggregate_region(provider, rows, queries, op, flags, coefficients, weights)
        return zipped

    def run(a, b):
        if pending(child):
            return GUARD_FALLBACK
        if inner:
            a, b = b, a
        if flags & _FIELD:
            a = (a, plan.field)
        if coefficients:
            return core._aggregate_region(provider, a, b, op, flags, coefficients)
        return core._aggregate_region(provider, a, b, op, flags)

    return run


def describe_aggregate(plan, args):
    inner, op, flags = plan.inner, plan.op, plan.flags
    child, moments = plan.child, plan.moments
    coefficients = plan.coefficients
    rows, queries = args[inner], args[0 if len(args) == 1 else 1 - inner]
    if flags & _SINGLE:
        size = len(rows)
        if flags & (_ZIP | _DELTA):
            size = min(size, len(args[1]))
        return dict(dispatch_mode="precompiled:indexed-aggregation" if 512 <= size <= 262144 else "python",
                    representation=plan.strategy, expression="single projection", field=plan.field,
                    moment_orders=moments.required_orders, inner_argument=inner, operation="sum")
    if flags & _ZIP:
        rows, queries = min(args[:2], key=len), args[2]
    cost = hook._aggregate_cost(rows, queries, op)
    report = dict(dispatch_mode="python", operation="count" if flags & _COUNT else "sum",
                  inner_argument=inner, expression=_OPERATIONS[op], representation=plan.strategy)
    if coefficients and not moments:
        report.update(coefficients=coefficients, moment_orders=(0, 1, 2))
    elif coefficients:
        report.update(coefficients=coefficients, moment_orders=moments.required_orders,
                      cuts=moments.cuts, weighted=moments.weighted, grouped=moments.grouped,
                      arithmetic="i64 inputs, i256 projection")
    if cost:
        prepare, stock = cost
        report.update(estimated_preparation_ns=prepare, estimated_stock_ns=stock)
        if prepare < 0.65 * stock:
            return {**report, "dispatch_mode": "precompiled:indexed-aggregation",
                    "native_backend": "Zig", "reason": "Complete batch subject to per-call snapshot guards"}
    return {**report, "reason": "Batch size or preparation cost declined indexing"}
