"""Bounded reduction recognition shared by prepared and closed-form kernels."""

from __future__ import annotations

import sys
import types

from epona.native_loader import BUILTIN_RANGE, GUARD_FALLBACK, core
from epona.tier3.bytecode_frontend import normalize_bytecode
from epona.tier3.prepared import _TOOLS, _original_builtin, collection_pending, region_signature


def _instructions(code):
    return [i for i in normalize_bytecode(code) if i.opname != "NOP"]


def _safe_constants(code, allow_child, lifted=False):
    if len(code.co_consts) > 16 or len(code.co_code) > 512 or code.co_nlocals > 16:
        return False
    for i, value in enumerate(code.co_consts):
        if value is None or (type(value) is int and -(1 << 63) <= value < 1 << 63):
            continue
        if lifted and ((type(value) is str and len(value) <= 4096) or
                       (type(value) is float and value == 0.5)):
            continue
        if (not allow_child or i > (2 if lifted else 1) or type(value) is not types.CodeType
                or not value.co_flags & 0x20 or not _safe_constants(value, False, lifted)):
            return False
        allow_child = False  # Exactly one generator, with or without a leading None.
    return all(type(name) is str for name in code.co_names) and len(code.co_names) <= 4


def _signature(code):
    # Code object equality includes source locations. Compare nested bytecode
    # by slot instead, including cell counts, flags and exception tables.
    constants = tuple(_signature(c) if type(c) is types.CodeType else c for c in code.co_consts)
    return (region_signature(code)[:-1], constants, len(code.co_cellvars), len(code.co_freevars),
            code.co_kwonlyargcount, code.co_flags & 0x3af)


def reduction(code, namespace, builtins, *, lifted=False):
    if (code.co_freevars or code.co_kwonlyargcount or code.co_flags & 0x3ac
            or type(namespace) is not dict or type(builtins) is not dict
            or not _safe_constants(code, sys.version_info >= (3, 12), lifted)):
        return None
    child = next((c for c in code.co_consts if type(c) is types.CodeType), None)
    outer = _instructions(code)
    body = _instructions(child) if child else outer
    loops = [i for i, inst in enumerate(body) if inst.opname == "FOR_ITER"]
    if not loops:
        return (outer, [], None) if not child and code.co_names == ("sum", "range") else None
    inner = body[loops[-1] + 1:]
    if not inner:
        return None
    if "sum" in code.co_names:
        end = "YIELD_VALUE" if child else "LIST_APPEND"
        stop = next((i for i, inst in enumerate(inner) if inst.opname == end), None)
    else:
        stop = next((i for i, inst in enumerate(inner) if inst.opname == "JUMP_BACKWARD"
                     and i and inner[i-1].opname == "STORE_FAST"), None)
    if stop is None or stop < 2:
        return None
    return outer, inner[:stop], child


def dependencies(code):
    names = code.co_names + tuple(name for c in code.co_consts if type(c) is types.CodeType
                                  for name in c.co_names)
    return tuple(dict.fromkeys(name for name in names if name != "append"))


def bindings_valid(code, namespace, builtins):
    names = dependencies(code)
    if names:
        # A dictionary lookup can run a foreign key's equality method.
        # Bound the proof even in modules with huge generated namespaces.
        if (len(namespace) + len(builtins) > 8192
                or any(type(key) is not str for d in (namespace, builtins) for key in d)):
            return False
        for name in names:
            value = namespace.get(name, builtins.get(name))
            if name == "range" and value is not BUILTIN_RANGE:
                return False
            if name != "range" and not _original_builtin(name, value):
                return False
    return True


def verify(code, parameters, body, *, json_import=False):
    # Only compiler-owned tokens, bounded integers and generated slot names
    # enter the witness. Never execute it or interpolate application names.
    source = f"def region({parameters}):\n{body}"
    # None requests both import layouts while sharing the original signature.
    # CPython can place NULL on the module load instead of LOAD_ATTR when
    # the same compilation unit includes the import.
    layouts = (True, False) if json_import is None else (json_import,)
    expected = _signature(code)
    for imported in layouts:
        unit = "import json\n" + source if imported else source
        constants = compile(unit, "<epona reduction>", "exec", dont_inherit=True).co_consts
        witness = next(c for c in constants if type(c) is types.CodeType) if imported else constants[0]
        if _signature(witness) == expected:
            return True
    return False


def sum_expression(expr, domain, child):
    contents = f"{expr} for {domain}"
    return f"sum({contents})" if child else f"sum([{contents}])"


def pending(child):
    if collection_pending():
        return True
    if child:
        monitoring = sys.monitoring
        for tool in _TOOLS:
            if monitoring.get_tool(tool) is not None and monitoring.get_local_events(tool, child):
                return True
    return False


def _operand(ins, params):
    if ins.opname == "LOAD_CONST" and type(ins.argval) is int:
        return ins.argval
    if ins.opname in ("LOAD_FAST", "LOAD_DEREF") and ins.argval in params:
        return (params[ins.argval],)
    return None


def _token(value, names):
    return names[value[0]] if type(value) is tuple else str(value)


def _term(body, index, params, names):
    """Map the one straight-line expression to the existing polynomial proof."""
    from epona.tier3.ir import IRInst
    from epona.tier3.kernel_matcher import _eval_poly_term, _i64_operand

    if not 1 <= len(body) <= 24:
        return None
    binary = {"+": "i64_add", "-": "i64_sub", "*": "i64_mul", "**": "i64_pow", "//": "i64_floordiv"}
    regs, stack = {}, []
    for reg, ins in enumerate(body):
        value = _operand(ins, params)
        if ins.opname == "LOAD_FAST" and ins.argval == index:
            regs[reg] = IRInst("load_slot", reg, args=(-1,))
            text = "i"
        elif value is not None:
            regs[reg] = (IRInst("load_slot", reg, args=value) if type(value) is tuple
                         else IRInst("const_i64", reg, args=(value,)))
            text = _token(value, names)
        elif ins.opname == "BINARY_OP" and ins.argrepr in binary and len(stack) >= 2:
            right, y = stack.pop()
            left, x = stack.pop()
            regs[reg] = IRInst(binary[ins.argrepr], reg, args=(left, right))
            text = f"({x} {ins.argrepr} {y})"
        else:
            return None
        stack.append((reg, text))
    if len(stack) != 1:
        return None
    root, text = stack[0]
    slots = {i: i for i in params.values()}
    divisor = None
    if regs[root].op == "i64_floordiv":
        root, denominator = regs[root].args
        divisor = _i64_operand(regs, denominator, slots)
        if divisor is None:
            return None
    poly = _eval_poly_term(regs, root, -1, slots, set())
    if poly is None or (divisor is not None and any(poly[2:])):
        return None
    return text, poly, divisor


def match_range(code, args, namespace, builtin_namespace):
    if (code.co_argcount != len(args) or len(args) > 8 or any(type(x) is not int for x in args)
            or code.co_names not in (("range",), ("sum", "range"))):
        return None
    parts = reduction(code, namespace, builtin_namespace)
    if parts is None:
        return None
    outer, body, child = parts
    params = {name: i for i, name in enumerate(code.co_varnames[:len(args)])}
    # CPython orders the generator's free variables lexically. Keep argument
    # positions for native operands but use their name ranks in the witness.
    order = sorted(params)
    names = [f"p{order.index(name)}" for name in params]
    start = next((i for i, x in enumerate(outer) if x.opname == "LOAD_GLOBAL" and x.argval == "range"), None)
    if start is None or (body and (body[0].opname != "STORE_FAST" or body[0].argval in params)):
        return None
    bounds = []
    for ins in outer[start+1:start+5]:
        if ins.opname == "CALL":
            break
        operand = _operand(ins, params)
        if operand is None:
            return None
        bounds.append(operand)
    if not 1 <= len(bounds) <= 3:
        return None
    call = f"range({', '.join(_token(x, names) for x in bounds)})"
    domain = f"i in {call}"
    if len(bounds) == 1:
        bounds.insert(0, 0)
    if len(bounds) == 2:
        bounds.append(1)
    seed = 0
    if not body:
        term = "i", (0, 1, 0, 0), None
        source = f"    return sum({call})"
    elif "sum" in code.co_names:
        term = _term(body[1:], body[0].argval, params, names)
        if term is None:
            return None
        source = f"    return {sum_expression(term[0], domain, child)}"
    else:
        seed = _operand(outer[0], params)
        if type(seed) is not int or not -5 <= seed <= 256 or body[-2].argrepr not in ("+=", "+"):
            return None
        term = _term(body[2:-2], body[0].argval, params, names)
        if term is None:
            return None
        update = "total += " if body[-2].argrepr == "+=" else "total = total + "
        source = f"    total = {seed}\n    for {domain}:\n        {update}{term[0]}\n    return total"
    if not verify(code, ", ".join(names), source):
        return None
    if not bindings_valid(code, namespace, builtin_namespace):
        return None
    _, (bias, scale, quadratic, cubic), divisor = term
    if quadratic or cubic:
        plan = (*bounds, seed, cubic, quadratic, scale, bias)
        family = "poly_range_sum"
    else:
        plan = (*bounds, scale, bias, seed)
        family = "affine_range_sum"
        if divisor is not None:
            plan += (divisor,)
            family = "affine_floor_sum"
    return family, plan, child


def range_runner(match, uses_sum):
    family, plan, child = match
    polynomial = family == "poly_range_sum"
    if not uses_sum:
        return (core.make_poly_kernel if polynomial else core.make_affine_kernel)(plan)

    def run(*args):
        if pending(child):
            return GUARD_FALLBACK
        if polynomial:
            return core.try_poly_range_sum(*(args[x[0]] if type(x) is tuple else x for x in plan))
        return core._try_affine_range_sum(plan, *args)

    return run
