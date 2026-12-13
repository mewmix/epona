"""Lift complete single sums and constant record paths into existing moments."""

from epona.tier3.moments import polynomial
from epona.tier3.reductions import bindings_valid, reduction, verify


def _field(body):
    """Strip one stable field path, retaining a source witness of every read."""
    if body[0].opname == "UNPACK_SEQUENCE":
        width = body[0].arg
        if not 2 <= width <= 8 or len(body) <= width+1:
            return None
        stores = body[1:width+1]
        if any(ins.opname not in ("STORE_FAST","POP_TOP") for ins in stores):
            return None
        names = [s.argval for s in stores]
        # 3.13+ may discard a repeated assignment to the same target.
        for j in range(width-2, -1, -1):
            if stores[j].opname == "POP_TOP":
                names[j] = names[j+1]
        selected = body[width+1].argval
        if selected not in names or names.count(selected) != 1:
            return None
        pos = names.index(selected)
        # Repeated targets (e.g. _, _, k) must have identical STORE slots.
        row = ", ".join("v" if key == selected else f"x{names.index(key)}" for key in names)
        return row, (width, pos), body[width+1:], selected, "v"
    if body[0].opname != "STORE_FAST":
        return None
    name = body[0].argval
    term, field = [], None
    i = 1
    while i < len(body):
        ins = body[i]
        term.append(ins)
        i += 1
        if ins.opname != "LOAD_FAST" or ins.argval != name:
            continue
        path = []
        while i+1 < len(body) and body[i].opname == "LOAD_CONST" and body[i+1].opname == "BINARY_SUBSCR":
            key = body[i].argval
            if type(key) not in (str, int) or len(path) >= 2:
                return None
            path.append(key)
            i += 2
        if field is not None and field != path:
            return None
        field = path
    if not field:
        return "v", (), term, name, "v"
    return "v", (0, *field), term, name, "v" + "".join(f"[{key!r}]" for key in field)


def lift_sum(code, args, namespace, builtins):
    # JSON field recognition only needs _field, not the general aggregation planner.
    from epona.tier3.aggregation import Plan, _PAIRS, _DELTA, _FIELD, _SCALAR, _SINGLE, _ZIP

    parts = reduction(code, namespace, builtins, lifted=True)
    if not parts or not parts[2] or not parts[1]:
        return None
    outer, body, child = parts
    batch = any(i.opname == "FOR_ITER" for i in outer)
    paired = "zip" in code.co_names
    inner = int(len(args) == 2 and not batch and not paired)
    if not any(type(args[inner]) is kind for kind in
               (list, tuple, range, memoryview, type({}.keys()), type({}.values()))):
        return None
    if (paired or batch) and (len(args) != 2 or
                              (type(args[1]) is not list and type(args[1]) is not tuple)):
        return None
    if len(body) > 40 or child.co_names or code.co_names[0] not in ("sum", "len"):
        return None
    flags, finish, field = _SCALAR | _SINGLE, None, ()
    parameters = "ignored, rows" if inner else "rows"
    prefix = ""
    # Only repr of exact bounded builtin constants enters the compiler witness.
    if code.co_consts and type(code.co_consts[0]) is str:
        prefix = f"    {code.co_consts[0]!r}\n"
    equal = "len" in code.co_names
    if "enumerate" in code.co_names:
        if paired or batch or len(body) != 6:
            return None
        flags |= _PAIRS
        result = polynomial(body[4:5], body[2].argval, weighted=True)
        text, domain = "w * v", "w, v in enumerate(rows)"
    elif paired:
        if batch or len(body) < 6 or body[0].opname != "UNPACK_SEQUENCE":
            return None
        parameters = "rows, other"
        if equal:
            messages = [c for c in code.co_consts if type(c) is str]
            if not messages:
                return None
            msg = repr(messages[-1])
            if "ValueError" in code.co_names:
                prefix += f"    if len(rows) != len(other): raise ValueError({msg})\n"
            else:
                prefix += f"    assert len(rows) == len(other), {msg}\n"
        # A zip supplies a weight or an exact signed difference per position.
        # Reuse the original first or second moment with a single zero query.
        if body[5].argrepr == "*":
            flags |= _ZIP
            result = polynomial(body[3:4], body[1].argval, weighted=True)
            text = "v * w"
        elif body[5].argrepr == "-" and len(body) == 8:
            flags |= _DELTA
            result = polynomial(body[3:4]+body[6:], body[1].argval)
            text = "(v - w) ** 2"
            if result and result[0].projections != ((0, 0, 0, 1, 0, 0),):
                return None
        else:
            return None
        domain = "v, w in zip(rows, other)"
    else:
        match = _field(body)
        if not match:
            return None
        row, field, term, name, access = match
        result = polynomial(term, name)
        if not result or result[0].cuts or result[2]:
            return None
        text = result[1].replace("v", access)
        domain = f"{row} in rows"
    if not result or result[0].cuts:
        return None
    source = f"sum({text} for {domain})"
    if batch:
        if not field:
            return None
        flags = _FIELD
        parameters = "rows, queries"
        source = f"[{source} for q in queries]"
    elif outer[-2].opname == "BUILD_TUPLE":
        source, finish = f"({source},)", "tuple"
    elif outer[-2].argrepr == "**":
        source, finish = f"{source} ** 0.5", "sqrt"
    if (verify(code, parameters, prefix+"    return "+source)
            and bindings_valid(code, namespace, builtins)):
        return Plan(inner, 8, flags, child, result[0], field, finish, equal)
    return None
