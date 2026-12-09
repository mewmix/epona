"""Version-aware CPython bytecode normalization frontend (3.11 - 3.15).

Derives opcode tables, inline-cache widths, and iterator/call stack effects
directly from the running CPython interpreter's `dis` module rather than
hardcoding CPython 3.12 bytecode assumptions.

Normalizes version-specific combined/borrowed instructions into a compact,
version-independent `NormInst` stream lowered by `tier3/lifter.py` into the
existing common Typed IR.
"""

from __future__ import annotations

from collections.abc import Mapping
import dis
import sys
import types


PY_MINOR_TUPLE: tuple[int, int] = sys.version_info[:2]

# Stack protocol metadata derived from the target CPython interpreter.
# 3.11-3.12 push [NULL, callable]; 3.13+ push [callable, NULL].
CALL_NULL_BEFORE_CALLABLE: bool = PY_MINOR_TUPLE < (3, 13)

# In 3.11, LOAD_ATTR uses unshifted co_names index (never pushes NULL) and
# LOAD_METHOD always pushes NULL/self. In 3.12+, LOAD_ATTR encodes push_null in bit 0.
LOAD_ATTR_HAS_NULL_BIT: bool = PY_MINOR_TUPLE >= (3, 12)


def _op_stack_effect(name: str, arg: int | None = None, *, jump: bool | None = None) -> int:
    op = dis.opmap.get(name)
    if op is None:
        return 0
    eff_arg = arg if op >= dis.HAVE_ARGUMENT else None
    if eff_arg is None and op >= dis.HAVE_ARGUMENT:
        eff_arg = 0
    return dis.stack_effect(op, eff_arg, jump=jump)


# Iterator stack layout derived directly from `dis.stack_effect`:
#   3.11: GET_ITER=+0 (1 slot), FOR_ITER(jump=True)=-1 (pops iter), no END_FOR/POP_ITER
#   3.12: GET_ITER=+0 (1 slot), FOR_ITER(jump=True)=+1, END_FOR=-2 (pops dead+iter)
#   3.13: GET_ITER=+0 (1 slot), FOR_ITER(jump=True)=+1, END_FOR=-1, followed by POP_TOP(-1)
#   3.14: GET_ITER=+0 (1 slot), FOR_ITER(jump=True)=+1, END_FOR=-1, POP_ITER=-1
#   3.15: GET_ITER=+1 (2 slots), FOR_ITER(jump=True)=+1, END_FOR=-1, POP_ITER=-2
ITER_STACK_SLOTS: int = 1 + _op_stack_effect("GET_ITER", 0)
FOR_ITER_EXIT_EFFECT: int = _op_stack_effect("FOR_ITER", 0, jump=True)
FOR_ITER_POPS_ON_EXIT: bool = FOR_ITER_EXIT_EFFECT < 0
END_FOR_POPS: int = max(0, -_op_stack_effect("END_FOR"))
POP_ITER_POPS: int = max(0, -_op_stack_effect("POP_ITER"))

# Version-derived inline cache entry table indexed by opcode byte (0..255).
def _build_inline_caches() -> tuple[int, ...]:
    raw = getattr(dis, "_inline_cache_entries", None)
    table = [0] * 256
    if isinstance(raw, Mapping):
        for name, count in raw.items():
            op = dis.opmap.get(name)
            if op is not None and 0 <= op < 256:
                table[op] = int(count)
    elif raw is not None:
        for i in range(min(256, len(raw))):
            table[i] = int(raw[i])
    return tuple(table)


INLINE_CACHES: tuple[int, ...] = _build_inline_caches()

_SUPPORTED_OPNAMES: frozenset[str] = frozenset(
    (
        "RESUME",
        "NOP",
        "CACHE",
        "PRECALL",
        "COPY_FREE_VARS",
        "EXTENDED_ARG",
        "NOT_TAKEN",
        "LOAD_DEREF",
        "END_FOR",
        "POP_ITER",
        "PUSH_NULL",
        "POP_TOP",
        "COPY",
        "SWAP",
        "LOAD_CONST",
        "LOAD_SMALL_INT",
        "LOAD_COMMON_CONSTANT",
        "LOAD_FAST",
        "LOAD_FAST_CHECK",
        "LOAD_FAST_BORROW",
        "LOAD_FAST_AND_CLEAR",
        "LOAD_FAST_LOAD_FAST",
        "LOAD_FAST_BORROW_LOAD_FAST_BORROW",
        "STORE_FAST",
        "STORE_FAST_LOAD_FAST",
        "STORE_FAST_STORE_FAST",
        "LOAD_GLOBAL",
        "LOAD_ATTR",
        "LOAD_METHOD",
        "BUILD_LIST",
        "LIST_APPEND",
        "BUILD_TUPLE",
        "UNPACK_SEQUENCE",
        "BINARY_OP",
        "UNARY_NEGATIVE",
        "UNARY_POSITIVE",
        "UNARY_INVERT",
        "UNARY_NOT",
        "TO_BOOL",
        "COMPARE_OP",
        "CONTAINS_OP",
        "BINARY_SUBSCR",
        "STORE_SUBSCR",
        "BINARY_SLICE",
        "STORE_SLICE",
        "BUILD_SLICE",
        "CALL",
        "MAKE_FUNCTION",
        "GET_ITER",
        "FOR_ITER",
        "JUMP_FORWARD",
        "JUMP_BACKWARD",
        "JUMP_BACKWARD_NO_INTERRUPT",
        "POP_JUMP_IF_FALSE",
        "POP_JUMP_IF_TRUE",
        "POP_JUMP_FORWARD_IF_FALSE",
        "POP_JUMP_FORWARD_IF_TRUE",
        "POP_JUMP_BACKWARD_IF_FALSE",
        "POP_JUMP_BACKWARD_IF_TRUE",
        "RETURN_VALUE",
        "RETURN_CONST",
    )
)

SUPPORTED_OPCODES: frozenset[int] = frozenset(
    dis.opmap[name] for name in _SUPPORTED_OPNAMES if name in dis.opmap
)

_OP_LIST_APPEND: int = dis.opmap.get("LIST_APPEND", -1)
_OP_EXTENDED_ARG: int = dis.opmap.get("EXTENDED_ARG", -1)

# Deterministic frontend contract identifier included in cache keys/manifests.
BYTECODE_FRONTEND_FINGERPRINT: str = (
    f"bf-v2-py{PY_MINOR_TUPLE[0]}.{PY_MINOR_TUPLE[1]}"
    f"-iter{ITER_STACK_SLOTS}-ef{END_FOR_POPS}-pi{POP_ITER_POPS}"
    f"-cn{int(CALL_NULL_BEFORE_CALLABLE)}"
)


def check_code_static_eligibility(code: types.CodeType) -> str | None:
    """O(N_bytecode) static check for permanent code-level rejections (independent of arg types).

    Uses target-interpreter inline cache widths to skip inline CACHE code units accurately.
    """
    if code.co_flags & (0x04 | 0x08 | 0x20 | 0x80 | 0x100 | 0x200):
        return "unsupported code flags (varargs/kwargs/generator/coroutine)"
    if code.co_kwonlyargcount != 0 or code.co_argcount > 8:
        return "unsupported argument signature (kwonly or >8 args)"
    if code.co_cellvars:
        return "creating inner closure cells not supported"
    bc = code.co_code
    n = len(bc)
    caches = INLINE_CACHES
    if code.co_exceptiontable:
        # PEP 709 inlined comprehensions emit an unreachable exception cleanup block;
        # allow if LIST_APPEND is present and defer full reachability check to lift_code_to_ir.
        i = 0
        has_list_append = False
        while i < n:
            op = bc[i]
            if op == _OP_LIST_APPEND:
                has_list_append = True
                break
            i += 2 + (caches[op] << 1)
        if not has_list_append:
            return "exception handling (try/except/with) not supported"
        return None
    i = 0
    supported = SUPPORTED_OPCODES
    while i < n:
        op = bc[i]
        if op not in supported:
            return f"unsupported bytecode opcode: {dis.opname[op]}"
        i += 2 + (caches[op] << 1)
    return None


class NormInst:
    """Version-independent normalized bytecode instruction."""

    __slots__ = ("offset", "opname", "arg", "argval", "argrepr", "push_null")

    def __init__(
        self,
        offset: int,
        opname: str,
        arg: int | None = None,
        argval: Any = None,
        argrepr: str = "",
        push_null: bool = False,
    ) -> None:
        self.offset = offset
        self.opname = opname
        self.arg = arg
        self.argval = argval
        self.argrepr = argrepr
        self.push_null = push_null

    def __repr__(self) -> str:
        return (
            f"NormInst(offset={self.offset!r}, opname={self.opname!r}, "
            f"arg={self.arg!r}, argval={self.argval!r}, push_null={self.push_null!r})"
        )


_IGNORED_OPS: frozenset[str] = frozenset(
    ("RESUME", "NOP", "CACHE", "PRECALL", "COPY_FREE_VARS", "EXTENDED_ARG", "NOT_TAKEN")
)


def normalize_bytecode(code: types.CodeType) -> list[NormInst]:
    """Normalize target CPython bytecode into a canonical `NormInst` sequence.

    Preserves exact jump offsets on the first emitted instruction of every original
    bytecode instruction so CFG leader discovery and jump resolution remain exact.
    """
    out: list[NormInst] = []
    # Use adaptive=False (default) to always inspect canonical unspecialized bytecode.
    for ins in dis.get_instructions(code):
        op = ins.opname
        off = ins.offset
        arg = ins.arg
        val = ins.argval
        rep = ins.argrepr

        if op in _IGNORED_OPS:
            out.append(NormInst(off, "NOP"))
            continue

        if op in ("LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_FAST_BORROW"):
            out.append(NormInst(off, "LOAD_FAST", arg=arg, argval=val, argrepr=rep))
            continue

        if op in ("LOAD_FAST_LOAD_FAST", "LOAD_FAST_BORROW_LOAD_FAST_BORROW"):
            assert arg is not None
            a1, a2 = arg >> 4, arg & 15
            n1 = val[0] if isinstance(val, tuple) and len(val) == 2 else ""
            n2 = val[1] if isinstance(val, tuple) and len(val) == 2 else ""
            out.append(NormInst(off, "LOAD_FAST", arg=a1, argval=n1))
            out.append(NormInst(-1, "LOAD_FAST", arg=a2, argval=n2))
            continue

        if op == "STORE_FAST_LOAD_FAST":
            assert arg is not None
            a1, a2 = arg >> 4, arg & 15
            n1 = val[0] if isinstance(val, tuple) and len(val) == 2 else ""
            n2 = val[1] if isinstance(val, tuple) and len(val) == 2 else ""
            out.append(NormInst(off, "STORE_FAST", arg=a1, argval=n1))
            out.append(NormInst(-1, "LOAD_FAST", arg=a2, argval=n2))
            continue

        if op == "STORE_FAST_STORE_FAST":
            assert arg is not None
            a1, a2 = arg >> 4, arg & 15
            n1 = val[0] if isinstance(val, tuple) and len(val) == 2 else ""
            n2 = val[1] if isinstance(val, tuple) and len(val) == 2 else ""
            out.append(NormInst(off, "STORE_FAST", arg=a1, argval=n1))
            out.append(NormInst(-1, "STORE_FAST", arg=a2, argval=n2))
            continue

        if op == "LOAD_SMALL_INT":
            out.append(NormInst(off, "LOAD_CONST", arg=arg, argval=int(val), argrepr=rep))
            continue

        if op == "LOAD_COMMON_CONSTANT":
            out.append(NormInst(off, "LOAD_CONST", arg=arg, argval=val, argrepr=rep))
            continue

        if op == "BINARY_OP" and rep == "[]":
            out.append(NormInst(off, "BINARY_SUBSCR", arg=None, argval=None, argrepr="[]"))
            continue

        if op == "LOAD_GLOBAL":
            push_null = bool(arg & 1) if arg is not None else False
            out.append(NormInst(off, "LOAD_GLOBAL", arg=arg, argval=val, argrepr=rep, push_null=push_null))
            continue

        if op == "LOAD_METHOD":
            # CPython 3.11 LOAD_METHOD always pushes NULL/self alongside method.
            out.append(NormInst(off, "LOAD_ATTR", arg=arg, argval=val, argrepr=rep, push_null=True))
            continue

        if op == "LOAD_ATTR":
            push_null = bool(arg & 1) if (LOAD_ATTR_HAS_NULL_BIT and arg is not None) else False
            out.append(NormInst(off, "LOAD_ATTR", arg=arg, argval=val, argrepr=rep, push_null=push_null))
            continue

        if op in ("POP_JUMP_FORWARD_IF_FALSE", "POP_JUMP_BACKWARD_IF_FALSE"):
            out.append(NormInst(off, "POP_JUMP_IF_FALSE", arg=arg, argval=val, argrepr=rep))
            continue

        if op in ("POP_JUMP_FORWARD_IF_TRUE", "POP_JUMP_BACKWARD_IF_TRUE"):
            out.append(NormInst(off, "POP_JUMP_IF_TRUE", arg=arg, argval=val, argrepr=rep))
            continue

        out.append(NormInst(off, op, arg=arg, argval=val, argrepr=rep))

    return out
