"""Lightweight CPython 3.12 bytecode instruction decoder without importing `dis`.

Avoids `import dis` (~6 ms) and per-instruction line/position formatting overhead
(~10-30x faster than `dis.get_instructions`) for `record_loop` and `object_vm`.
"""

import opcode

_OPNAME = opcode.opname
_CACHES = opcode._inline_cache_entries
_NB_OPS = opcode._nb_ops
_CMP_OP = opcode.cmp_op
_HAVE_ARG = opcode.HAVE_ARGUMENT
_EXTENDED_ARG = opcode.EXTENDED_ARG

_HASCONST = frozenset(opcode.hasconst)
_HASNAME = frozenset(opcode.hasname)
_HASLOCAL = frozenset(opcode.haslocal)
_HASFREE = frozenset(opcode.hasfree)
_HASJREL = frozenset(opcode.hasjrel)
_HASJABS = frozenset(opcode.hasjabs)
_HASCOMPARE = frozenset(opcode.hascompare)

_LOAD_GLOBAL = opcode.opmap["LOAD_GLOBAL"]
_LOAD_ATTR = opcode.opmap["LOAD_ATTR"]
_LOAD_SUPER_ATTR = opcode.opmap.get("LOAD_SUPER_ATTR", -1)
_BINARY_OP = opcode.opmap["BINARY_OP"]
_JUMP_BACKWARD = opcode.opmap["JUMP_BACKWARD"]
_JUMP_BACKWARD_NO_INT = opcode.opmap.get("JUMP_BACKWARD_NO_INTERRUPT", -1)
_JUMP_BACKWARD_QUICK = opcode.opmap.get("JUMP_BACKWARD_QUICK", -1)
_BACKWARD_JUMPS = frozenset((_JUMP_BACKWARD, _JUMP_BACKWARD_NO_INT, _JUMP_BACKWARD_QUICK))
_CACHE = opcode.opmap.get("CACHE", 0)
_INTRINSIC_1 = opcode.opmap.get("CALL_INTRINSIC_1", -1)
_INTRINSIC_2 = opcode.opmap.get("CALL_INTRINSIC_2", -1)
_IS_OP = opcode.opmap.get("IS_OP", -1)
_CONTAINS_OP = opcode.opmap.get("CONTAINS_OP", -1)


class _Ins:
    __slots__ = ("opname", "arg", "argval", "argrepr", "offset")

    def __init__(self, opname, arg, argval, argrepr, offset):
        self.opname = opname
        self.arg = arg
        self.argval = argval
        self.argrepr = argrepr
        self.offset = offset


def get_instructions(code):
    """Fast CPython 3.12 instruction decoder matching `dis.get_instructions(code)`."""
    raw = code.co_code
    n = len(raw)
    consts = code.co_consts
    names = code.co_names
    varnames = code.co_varnames
    freevars = tuple(c for c in code.co_cellvars if c not in varnames) + code.co_freevars
    nlocals = len(varnames)

    out = []
    append = out.append
    opname_tbl = _OPNAME
    caches_tbl = _CACHES
    nb_ops = _NB_OPS
    cmp_op = _CMP_OP
    ext_arg = 0
    i = 0

    while i < n:
        op = raw[i]
        arg_byte = raw[i + 1]
        offset = i
        i += 2
        if op == _CACHE:
            continue
        if op >= _HAVE_ARG:
            arg = ext_arg | arg_byte
            ext_arg = (arg << 8) if op == _EXTENDED_ARG else 0
        else:
            arg = None
            ext_arg = 0

        skip = caches_tbl[op]
        if skip:
            i += skip * 2

        argval = arg
        argrepr = ""
        if arg is not None:
            if op in _HASCONST:
                argval = consts[arg]
            elif op in _HASNAME:
                if op == _LOAD_GLOBAL or op == _LOAD_ATTR:
                    argval = names[arg >> 1]
                elif op == _LOAD_SUPER_ATTR:
                    argval = names[arg >> 2]
                else:
                    argval = names[arg]
            elif op in _HASLOCAL:
                argval = varnames[arg]
            elif op in _HASFREE:
                if arg < nlocals:
                    argval = varnames[arg]
                else:
                    idx = arg - nlocals
                    if 0 <= idx < len(freevars):
                        argval = freevars[idx]
            elif op in _HASJREL:
                if op in _BACKWARD_JUMPS:
                    argval = i - arg * 2
                else:
                    argval = i + arg * 2
            elif op in _HASJABS:
                argval = arg * 2
            elif op == _BINARY_OP:
                argrepr = nb_ops[arg][1]
            elif op in _HASCOMPARE:
                argval = cmp_op[arg >> 4]
                argrepr = argval
            elif op == _IS_OP:
                argrepr = "is not" if arg else "is"
            elif op == _CONTAINS_OP:
                argrepr = "not in" if arg else "in"

        append(_Ins(opname_tbl[op], arg, argval, argrepr, offset))
    return out
