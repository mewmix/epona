"""Inline a single-use generator into the existing append/fold IR producer."""

from __future__ import annotations

import dis
import types

from epona.tier3.bytecode_frontend import ITER_STACK_SLOTS, NormInst, normalize_bytecode


_JUMPS = {
    "FOR_ITER", "JUMP_FORWARD", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT",
    "POP_JUMP_IF_FALSE", "POP_JUMP_IF_TRUE", "POP_JUMP_IF_NONE", "POP_JUMP_IF_NOT_NONE",
}


def _generator_loop(code: types.CodeType) -> list[NormInst] | None:
    if code.co_argcount != 1 or code.co_freevars or code.co_cellvars:
        return None
    raw = normalize_bytecode(code)
    headers = [i for i, inst in enumerate(raw) if inst.opname == "FOR_ITER"]
    if len(headers) != 1:
        return None
    start = headers[0]
    if any(inst.opname not in {"NOP", "RETURN_GENERATOR", "POP_TOP", "LOAD_FAST", "GET_ITER"}
           or (inst.opname == "LOAD_FAST" and inst.arg != 0) for inst in raw[:start]):
        return None
    returns = [i for i, inst in enumerate(raw) if inst.opname in {"RETURN_VALUE", "RETURN_CONST"}]
    if len(returns) != 1 or returns[0] <= start:
        return None
    stop = returns[0]
    finish = raw[stop]
    if finish.opname == "RETURN_VALUE":
        if raw[stop - 1].opname != "LOAD_CONST" or raw[stop - 1].argval is not None:
            return None
        stop -= 1
    elif finish.argval is not None:
        return None
    if code.co_exceptiontable:
        handlers = {inst.offset: inst for inst in raw[returns[0] + 1:]}
        if any(entry.target not in handlers or handlers[entry.target].opname != "CALL_INTRINSIC_1"
               or handlers[entry.target].argrepr != "INTRINSIC_STOPITERATION_ERROR"
               for entry in dis.Bytecode(code).exception_entries):
            return None
    yields = [i for i in range(start, stop) if raw[i].opname == "YIELD_VALUE"]
    if len(yields) != 1:
        return None
    produced = yields[0]
    resume = produced + 1
    while resume < stop and raw[resume].opname == "NOP":
        resume += 1
    if raw[resume].opname != "POP_TOP":
        return None
    if any(inst.opname in {"LOAD_FAST", "STORE_FAST"} and inst.arg == 0 for inst in raw[start:stop]):
        return None
    # Keep the generator's loop, exit cleanup and jump destinations. The send
    # result is unused and the yielded scalar feeds the consumer directly.
    loop = raw[start:stop] + [NormInst(raw[stop].offset, "NOP")]
    loop[produced - start] = NormInst(raw[produced].offset, "LIST_APPEND", ITER_STACK_SLOTS + 1)
    loop[resume - start] = NormInst(raw[resume].offset, "NOP")
    offsets = {inst.offset for inst in loop}
    if any(inst.opname in _JUMPS and inst.argval not in offsets for inst in loop):
        return None
    return loop


def inline_generator_producers(code: types.CodeType, raw: list[NormInst]) -> tuple[list[NormInst], int]:
    """Recognize a direct ``sum(x for x in values ...)`` with no escaping generator."""
    if code.co_exceptiontable or "sum" not in code.co_names or not any(i.opname == "MAKE_FUNCTION" for i in raw):
        return raw, code.co_nlocals
    meaningful = [i for i, inst in enumerate(raw) if inst.opname != "NOP"]
    jump_targets = {inst.argval for inst in raw if inst.opname in _JUMPS}
    offset = len(code.co_code) + 1
    next_local = code.co_nlocals
    replacements = {}
    for pos, start in enumerate(meaningful):
        prefix = [raw[i] for i in meaningful[pos:pos + 4]]
        if tuple(inst.opname for inst in prefix) != ("LOAD_GLOBAL", "LOAD_CONST", "MAKE_FUNCTION", "LOAD_FAST"):
            continue
        callee, constant, make_fn, source = prefix
        inner = constant.argval
        if callee.argval != "sum" or not callee.push_null or make_fn.arg not in (None, 0):
            continue
        if type(inner) is not types.CodeType or inner.co_name != "<genexpr>":
            continue
        tail = pos + 4
        if tail < len(meaningful) and raw[meaningful[tail]].opname == "GET_ITER":
            tail += 1
        if tail + 1 >= len(meaningful):
            continue
        call = raw[meaningful[tail]]
        consume = raw[meaningful[tail + 1]]
        if (call.opname, call.arg, consume.opname, consume.arg) != ("CALL", 0, "CALL", 1):
            continue
        end = meaningful[tail] + 1
        if any(inst.offset in jump_targets for inst in raw[start + 1:end]):
            continue
        loop = _generator_loop(inner)
        if loop is None:
            continue
        offsets = {inst.offset: offset + i for i, inst in enumerate(loop) if inst.offset >= 0}
        offset += len(loop)
        inlined = [callee, NormInst(constant.offset, "BUILD_LIST", 0), source,
                   NormInst(call.offset, "GET_ITER")]
        for inst in loop:
            arg = inst.arg
            if inst.opname in {"LOAD_FAST", "STORE_FAST"}:
                arg += next_local
            target = offsets[inst.argval] if inst.opname in _JUMPS else inst.argval
            inlined.append(NormInst(offsets.get(inst.offset, -1), inst.opname, arg, target,
                                    inst.argrepr, inst.push_null))
        next_local += inner.co_nlocals
        replacements[start] = (end, inlined)
    result = []
    i = 0
    while i < len(raw):
        if i in replacements:
            i, body = replacements[i]
            result.extend(body)
        else:
            result.append(raw[i])
            i += 1
    return result, next_local
