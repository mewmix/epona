"""Bounded polynomial arithmetic on inclusive integer partitions of v - q."""

from epona.tier3.moment_ir import MomentIR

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


_END = 1 << 65  # greater than any difference of two signed 64-bit operands
_ZERO = (0,) * 6


def _negate(parts):
    return [(end, tuple(-c for c in p)) for end, p in parts]


def _combine(left, right, op):
    result = []

    def emit(end, p):
        if result and result[-1][1] == p:
            result[-1] = end, p
        else:
            result.append((end, p))

    lower = -_END
    for end in sorted({x for x, _ in left + right}):
        a, b = (next(p for x, p in parts if x >= end) for parts in (left, right))
        if op == "*":
            product = _multiply(a, b)
            if product is None:
                return None
            emit(end, product)
        elif op in ("+", "-"):
            emit(end, tuple(x+y if op == "+" else x-y for x, y in zip(a, b)))
        else:
            # A single crossing can be proved when a-b = slope*(v-q)+bias.
            bias, slope, q, *rest = (x-y for x, y in zip(a, b))
            if slope != -q or any(rest):
                return None
            if op == "min":
                a, b = b, a
            if slope == 0:
                emit(end, a if bias >= 0 else b)
            else:
                if slope < 0:
                    a, b = b, a
                cut = min(end, -bias // slope)
                if cut > lower:
                    emit(cut, b)
                if cut < end:
                    emit(end, a)
        lower = end
    return result if len(result) <= 3 else None


def _expression(instructions, inner_name):
    stack = []
    calls = []
    for ins in instructions:
        if ins.opname in ("LOAD_FAST", "LOAD_DEREF"):
            if ins.argval == inner_name:
                value, text = [(_END, (0, 1, 0, 0, 0, 0))], "v"
            else:
                value, text = [(_END, (0, 0, 1, 0, 0, 0))], "q"
        elif ins.opname == "LOAD_CONST" and type(ins.argval) is int:
            value, text = [(_END, (ins.argval, 0, 0, 0, 0, 0))], str(ins.argval)
        elif ins.opname == "LOAD_GLOBAL" and ins.argval in ("abs", "min", "max"):
            calls.append((ins.argval, len(stack)))
            continue
        elif ins.opname == "CALL" and calls:
            name, base = calls.pop()
            if len(stack) - base != ins.arg or ins.arg != (1 if name == "abs" else 2):
                return None
            b, y = stack.pop()
            if name == "abs":
                value, text = _combine(b, _negate(b), "max"), f"abs({y})"
            else:
                a, x = stack.pop()
                value, text = _combine(a, b, name), f"{name}({x}, {y})"
        elif ins.opname == "UNARY_NEGATIVE" and stack:
            poly, operand = stack.pop()
            value, text = _negate(poly), f"(-{operand})"
        elif ins.opname == "BINARY_OP" and len(stack) >= 2:
            right, y = stack.pop()
            left, x = stack.pop()
            op = ins.argrepr
            if op in ("+", "-", "*"):
                value = _combine(left, right, op)
            elif op == "**" and y == "2":
                value = _combine(left, left, "*")
            else:
                return None
            text = f"({x} {op} {y})"
        else:
            return None
        if not value or any(not -(1 << 63) <= c < 1 << 63 for _, p in value for c in p):
            return None
        stack.append((value, text))
    return stack[0] if len(stack) == 1 and not calls else None


def _conditional(term, name):
    op = term[2].argval
    reverse = term[0].argval != name
    test = f"q {op} v" if reverse else f"v {op} q"
    lower = (op in ("<", "<=")) != reverse
    cut = 0 if (len(op) == 2) == lower else -1
    split = next((i for i, ins in enumerate(term) if ins.opname == "JUMP_FORWARD"), None)
    if split:
        a = _expression(term[4:split], name)
        b = _expression(term[split+1:], name)
    else:
        a = _expression(term[5:] if term[4].opname == "JUMP_BACKWARD" else term[4:], name)
        b = [(_END, _ZERO)], "0"
    if not a or not b or len(a[0]) != 1 or len(b[0]) != 1:
        return None
    text = f"({a[1]} if {test} else {b[1]})" if split else a[1]
    if not lower:
        a, b = b, a
    return [(cut, a[0][0][1]), (_END, b[0][0][1])], text, "" if split else test


def polynomial(term, name, *, weighted=False, grouped=False):
    """Derive moments and a compiler witness. The caller checks the entire region."""
    if not 1 <= len(term) <= 32:
        return None
    predicate = ""
    if len(term) >= 5 and term[2].opname == "COMPARE_OP" and term[2].argval in ("<", "<=", ">", ">="):
        match = _conditional(term, name)
        if not match:
            return None
        parts, text, predicate = match
    else:
        match = _expression(term, name)
        if not match:
            return None
        parts, text = match
    if weighted and any(abs(c) > 1 << 22 for _, p in parts for c in p):
        return None
    if len(parts) == 1:
        return MomentIR((parts[0][1],), (), weighted, grouped), text, predicate
    if len(parts) == 2:
        parts.insert(1, (parts[0][0], _ZERO))
    (a, first), (b, mid), (_, last) = parts
    if -(1 << 63) <= a <= b < 1 << 63:
        return MomentIR((first, mid, last), (a, b), weighted, grouped), text, predicate
    return None
