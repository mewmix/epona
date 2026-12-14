"""Complete-region bytecode-witness recognition for exact integer convolution and correlation.

Extends Epona's existing Tier 3 structural kernel path without introducing a separate compiler.
Every candidate is verified against an exact compiler-owned bytecode witness (same mechanism
as `reductions.py` and `aggregation.py`), guarded by `PyDict_Watch` on globals and builtins,
and falls back conservatively to CPython on any non-exact integer, overflow, empty edge case,
shadowed binding, or unsupported domain.
"""

from __future__ import annotations

import inspect
import types

from epona.native_loader import GUARD_FALLBACK, core
from epona.tier3.reductions import _signature, bindings_valid, dependencies, verify

# Mode and flag constants mirroring native/module_core.c & native/ntt.zig
MODE_LINEAR = 0
MODE_CORRELATE = 1
MODE_CYCLIC = 2

FLAG_STRIP_TRAILING = 1
FLAG_EMPTY_RETURNS_EMPTY = 2
FLAG_HAS_LEN_ARG = 4
FLAG_STRIP_LEADING = 8

# Canonical witness templates: (params, body, mode, flags, family)
_TWO_ARG_WITNESSES: tuple[tuple[str, str, int, int, str], ...] = (
    # 1. Standard nested range linear convolution
    (
        "a, b",
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i in range(len(a)):\n"
        "        for j in range(len(b)):\n"
        "            out[i + j] += a[i] * b[j]\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 2. Nested range linear convolution with empty check
    (
        "a, b",
        "    if not a or not b:\n"
        "        return []\n"
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i in range(len(a)):\n"
        "        for j in range(len(b)):\n"
        "            out[i + j] += a[i] * b[j]\n"
        "    return out",
        MODE_LINEAR,
        FLAG_EMPTY_RETURNS_EMPTY,
        "convolve_linear",
    ),
    # 3. Nested range with local na, nb
    (
        "a, b",
        "    na, nb = len(a), len(b)\n"
        "    out = [0] * (na + nb - 1)\n"
        "    for i in range(na):\n"
        "        for j in range(nb):\n"
        "            out[i + j] += a[i] * b[j]\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 4. Nested range with sparse skip `if x:`
    (
        "a, b",
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i in range(len(a)):\n"
        "        x = a[i]\n"
        "        if x:\n"
        "            for j in range(len(b)):\n"
        "                out[i + j] += x * b[j]\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 5. Nested enumerate linear convolution
    (
        "a, b",
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i, x in enumerate(a):\n"
        "        for j, y in enumerate(b):\n"
        "            out[i + j] += x * y\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 6. Nested enumerate with empty check
    (
        "a, b",
        "    if not a or not b:\n"
        "        return []\n"
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i, x in enumerate(a):\n"
        "        for j, y in enumerate(b):\n"
        "            out[i + j] += x * y\n"
        "    return out",
        MODE_LINEAR,
        FLAG_EMPTY_RETURNS_EMPTY,
        "convolve_linear",
    ),
    # 7. Nested enumerate with sparse skip
    (
        "a, b",
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i, x in enumerate(a):\n"
        "        if x:\n"
        "            for j, y in enumerate(b):\n"
        "                out[i + j] += x * y\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 8. Output-indexed loop linear convolution (signal / SymPy inner form)
    (
        "a, b",
        "    na, nb = len(a), len(b)\n"
        "    out = []\n"
        "    for k in range(na + nb - 1):\n"
        "        total = 0\n"
        "        for j in range(max(0, k - nb + 1), min(na, k + 1)):\n"
        "            total += a[j] * b[k - j]\n"
        "        out.append(total)\n"
        "    return out",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 9. Output-indexed generator-sum comprehension
    (
        "a, b",
        "    return [sum(a[j] * b[k - j] for j in range(max(0, k - len(b) + 1), min(len(a), k + 1))) "
        "for k in range(len(a) + len(b) - 1)]",
        MODE_LINEAR,
        0,
        "convolve_linear",
    ),
    # 10. All-lag cross-correlation (range form with nb = len(b))
    (
        "a, b",
        "    nb = len(b)\n"
        "    out = [0] * (len(a) + nb - 1)\n"
        "    for i in range(len(a)):\n"
        "        for j in range(nb):\n"
        "            out[i + nb - 1 - j] += a[i] * b[j]\n"
        "    return out",
        MODE_CORRELATE,
        0,
        "correlate_full",
    ),
    # 11. All-lag cross-correlation (enumerate form)
    (
        "a, b",
        "    nb = len(b)\n"
        "    out = [0] * (len(a) + nb - 1)\n"
        "    for i, x in enumerate(a):\n"
        "        for j, y in enumerate(b):\n"
        "            out[i + nb - 1 - j] += x * y\n"
        "    return out",
        MODE_CORRELATE,
        0,
        "correlate_full",
    ),
    # 12. All-lag cross-correlation (direct len(b))
    (
        "a, b",
        "    out = [0] * (len(a) + len(b) - 1)\n"
        "    for i in range(len(a)):\n"
        "        for j in range(len(b)):\n"
        "            out[i + len(b) - 1 - j] += a[i] * b[j]\n"
        "    return out",
        MODE_CORRELATE,
        0,
        "correlate_full",
    ),
)

_THREE_ARG_WITNESSES: tuple[tuple[str, str, int, int, str], ...] = (
    # 1. Truncated polynomial multiplication
    (
        "a, b, limit",
        "    out = [0] * limit\n"
        "    for i in range(min(len(a), limit)):\n"
        "        for j in range(min(len(b), limit - i)):\n"
        "            out[i + j] += a[i] * b[j]\n"
        "    return out",
        MODE_LINEAR,
        FLAG_HAS_LEN_ARG,
        "convolve_truncated",
    ),
    # 2. Cyclic convolution (enumerate)
    (
        "a, b, mod",
        "    out = [0] * mod\n"
        "    for i, x in enumerate(a):\n"
        "        for j, y in enumerate(b):\n"
        "            out[(i + j) % mod] += x * y\n"
        "    return out",
        MODE_CYCLIC,
        FLAG_HAS_LEN_ARG,
        "convolve_cyclic",
    ),
    # 3. Cyclic convolution (range)
    (
        "a, b, mod",
        "    out = [0] * mod\n"
        "    for i in range(len(a)):\n"
        "        for j in range(len(b)):\n"
        "            out[(i + j) % mod] += a[i] * b[j]\n"
        "    return out",
        MODE_CYCLIC,
        FLAG_HAS_LEN_ARG,
        "convolve_cyclic",
    ),
)

# Exact witness source for upstream SymPy 1.14 `convolution_int` (placeholder docstring aligns co_consts[0] on 3.14+).
_SYMPY_CONVOLUTION_INT_BODY = '''\
    """doc"""
    B = max(abs(c) for c in a)*max(abs(c) for c in b)*(1 + min(len(a) - 1, len(b) - 1))
    x, power = MPZ(1), 0
    while x <= (2*B):
        x <<= 1
        power += 1

    def to_integer(poly):
        n, mul = MPZ(0), 0
        for c in reversed(poly):
            if c and not mul: mul = -1 if c < 0 else 1
            n <<= power
            n += mul*int(c)
        return mul, n

    (a_mul, a_packed), (b_mul, b_packed) = to_integer(a), to_integer(b)
    result = a_packed * b_packed

    mul = a_mul * b_mul
    mask, half, borrow, poly = x - 1, x >> 1, 0, []
    while result or borrow:
        coeff = (result & mask) + borrow
        result >>= power
        borrow = coeff >= half
        poly.append(mul * int(coeff if coeff < half else coeff - x))
    return poly or [0]
'''

_WITNESS_CACHE: dict[tuple[str, str], object] = {}


def _sig_ignore_docstring(code: types.CodeType):
    """Compare code signature ignoring an optional leading docstring in co_consts."""
    consts = code.co_consts
    if consts and type(consts[0]) is str:
        consts = (None,) + consts[1:]
    norm = tuple(
        _sig_ignore_docstring(c) if type(c) is types.CodeType else c
        for c in consts
    )
    sig = _signature(code)
    return (sig[0], norm, sig[2], sig[3], sig[4], sig[5])


def _compiled_sig(params: str, body: str, *, ignore_doc: bool = False):
    key = (params, body)
    if key not in _WITNESS_CACHE:
        unit = f"def region({params}):\n{body}"
        w = compile(unit, "<epona convolve>", "exec", dont_inherit=True).co_consts[0]
        _WITNESS_CACHE[key] = _sig_ignore_docstring(w) if ignore_doc else _signature(w)
    return _WITNESS_CACHE[key]


def _is_genuine_mpz_ctor(mpz: object) -> bool:
    """Verify MPZ by genuine constructor object identity (never spoofable __name__/__module__)."""
    if mpz is int:
        return True
    import sys

    if type(mpz) is not type:
        return False
    for mod_name, attr_name in (
        ("gmpy2.gmpy2", "mpz"),
        ("gmpy2", "mpz"),
        ("gmpy", "mpz"),
        ("flint", "fmpz"),
        ("flint.types.fmpz", "fmpz"),
    ):
        mod = sys.modules.get(mod_name)
        if mod is None:
            continue
        real_ctor = getattr(mod, attr_name, None)
        if real_ctor is not None and mpz is real_ctor:
            # Ensure the loaded module is an actual C-extension module (not a pure-Python spoof)
            mod_file = getattr(mod, "__file__", "") or ""
            if mod_file.endswith((".so", ".pyd")) or ".cpython-" in mod_file:
                return True
    return False


def _match_sympy_convolution_int(code: types.CodeType, namespace: dict, builtin_ns: dict):
    if (
        code.co_argcount != 2
        or code.co_kwonlyargcount != 0
        or code.co_freevars
        or code.co_names != ("max", "min", "len", "MPZ", "append", "int")
        or type(namespace) is not dict
        or type(builtin_ns) is not dict
    ):
        return None
    if _sig_ignore_docstring(code) != _compiled_sig("a, b", _SYMPY_CONVOLUTION_INT_BODY, ignore_doc=True):
        return None
    # Verify MPZ by genuine constructor identity and confirm builtins are unshadowed
    mpz = namespace.get("MPZ")
    if mpz is None or not _is_genuine_mpz_ctor(mpz):
        return None
    import builtins as _bi

    for bname in ("max", "min", "len", "int", "abs", "reversed"):
        if bname in namespace:
            return None
        val = builtin_ns.get(bname)
        if val is not getattr(_bi, bname):
            return None
    watched = ("MPZ", "max", "min", "len", "int", "abs", "reversed")
    return ("sympy_convolution_int", MODE_LINEAR, FLAG_STRIP_TRAILING, watched)


class ConvolvePlan:
    __slots__ = ("family", "mode", "flags", "watched_globals", "nargs", "sympy_dup_mul")

    def __init__(
        self,
        family: str,
        mode: int,
        flags: int,
        watched_globals: tuple[str, ...],
        nargs: int,
        sympy_dup_mul: bool = False,
    ):
        self.family = family
        self.mode = mode
        self.flags = flags
        self.watched_globals = watched_globals
        self.nargs = nargs
        self.sympy_dup_mul = sympy_dup_mul


def match_convolution(
    code: types.CodeType,
    args: tuple,
    namespace: dict,
    builtin_namespace: dict,
) -> ConvolvePlan | None:
    if (
        not hasattr(core, "make_convolve_kernel")
        or len(args) not in (2, 3)
        or code.co_argcount != len(args)
        or code.co_kwonlyargcount != 0
        or code.co_freevars
        or type(args[0]) not in (list, tuple)
        or type(args[1]) not in (list, tuple)
    ):
        return None

    # 1. Check unchanged upstream SymPy `convolution_int`
    if len(args) == 2 and "MPZ" in code.co_names:
        m = _match_sympy_convolution_int(code, namespace, builtin_namespace)
        if m is not None:
            family, mode, flags, watched = m
            return ConvolvePlan(family, mode, flags, watched, 2)
        return None

    # 2. Check standard pure-Python 2-arg and 3-arg convolution/correlation shapes
    if len(code.co_code) > 512 or code.co_cellvars:
        return None
    allowed_names = {"range", "len", "enumerate", "sum", "min", "max", "append"}
    if any(n not in allowed_names for n in code.co_names):
        return None

    witnesses = _TWO_ARG_WITNESSES if len(args) == 2 else _THREE_ARG_WITNESSES
    if len(args) == 3 and type(args[2]) is not int:
        return None

    sig = _signature(code)
    for params, body, mode, flags, family in witnesses:
        if sig == _compiled_sig(params, body):
            if not bindings_valid(code, namespace, builtin_namespace):
                return None
            return ConvolvePlan(family, mode, flags, dependencies(code), len(args))

    return None


def make_convolution_capsule(plan: ConvolvePlan):
    return core.make_convolve_kernel(plan.mode, plan.flags, 0, 5)
