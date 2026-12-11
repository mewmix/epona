"""Match a complete inlined set-algebra comprehension before Tier 3 lowering."""

from __future__ import annotations

import builtins
import gc
import sys
import types

from epona.native_loader import GUARD_FALLBACK, core, hook


def _signature(code):
    return (code.co_code, code.co_names, code.co_exceptiontable,
            code.co_argcount, code.co_nlocals, code.co_stacksize)


def _patterns():
    namespace = {}
    a, b = "rows[i]", "rows[j]"
    expressions = (
        (0, f"len({a} & {b})"), (1, f"len({a} | {b})"), (2, f"len({a} ^ {b})"), (3, f"len({a} - {b})"),
        (4, f"{a}.isdisjoint({b})"), (5, f"{a}.issubset({b})"), (6, f"{a}.issuperset({b})"),
        (0, f"len({a}.intersection({b}))"),
    )
    result = []
    for op, expression in expressions:
        forms = [f"    return [{expression} for i, j in pairs]"]
        if op < 4 and ".intersection" not in expression:
            forms.append(f"    result = []\n    for i, j in pairs:\n"
                         f"        result.append({expression})\n    return result")
        for body in forms:
            exec(f"def region(rows, pairs):\n{body}", namespace)
            template = namespace["region"].__code__
            result.append((_signature(template), op, "len" in template.co_names))
    return result


_PATTERNS = _patterns() if sys.version_info >= (3, 12) else ()
_NAMES = ("intersection_cardinality", "union_cardinality", "symmetric_difference_cardinality",
          "difference_cardinality", "isdisjoint", "issubset", "issuperset")


def match_set_region(code, args, namespace, builtin_namespace):
    if not hasattr(hook, "_set_provider") or not hasattr(core, "_set_region") or not _PATTERNS:
        return None
    if (code.co_freevars or code.co_cellvars or code.co_kwonlyargcount or code.co_flags & 0x3AC
            or type(namespace) is not dict or type(builtin_namespace) is not dict or len(args) != 2):
        return None
    if (len(code.co_consts) != 1 or code.co_consts[0] is not None
            or any(type(name) is not str for name in code.co_names)):
        return None
    rows, pairs = args
    if (type(rows) not in (list, tuple) or not rows or type(rows[0]) not in (set, frozenset)
            or type(pairs) not in (list, tuple)):
        return None
    # Match the full instruction stream and exception table, including local
    # restoration on normal and exceptional PEP 709 comprehension exits.
    signature = _signature(code)
    for expected, op, needs_len in _PATTERNS:
        if signature != expected:
            continue
        if needs_len:
            length = namespace.get("len", builtin_namespace.get("len"))
            if (type(length) is not types.BuiltinFunctionType or length.__self__ is not builtins
                    or length.__name__ != "len"):
                return None
            return op, length
        return op, None
    return None


def set_region_runner(plan, namespace, builtin_namespace):
    op, length = plan
    provider = hook._set_provider()

    def run(rows, pairs):
        if length is not None and namespace.get("len", builtin_namespace.get("len")) is not length:
            return GUARD_FALLBACK
        # The stock comprehension has at most a few live GC-tracked
        # temporaries. Leave collection and Python callbacks to CPython when
        # the generation-0 threshold is close or callbacks are installed.
        threshold = gc.get_threshold()[0]
        if gc.callbacks or (threshold and gc.isenabled() and gc.get_count()[0] + 32 >= threshold):
            return GUARD_FALLBACK
        return core._set_region(provider, rows, pairs, op)

    return run


def describe_set_region(plan, args):
    op, _ = plan
    rows, pairs = args
    result = {"dispatch_mode": "python", "operation": _NAMES[op], "representation": "python_set"}
    admission = hook._set_admission(rows, pairs, op)
    if admission is None:
        return {**result, "reason": "Set batch input guards declined preparation"}
    preparation_ns, stock_ns = admission
    result.update(estimated_preparation_ns=preparation_ns, estimated_stock_ns=stock_ns)
    if preparation_ns >= 0.65 * stock_ns:
        return {**result, "reason": "Estimated preparation exceeds the set-batch admission budget"}
    pair_plan = core._set_pairs(pairs, len(rows))
    snapshot = hook._prepare_set_rows(rows, False) if pair_plan is not None else None
    if snapshot is None:
        return {**result, "reason": "Set batch pair or key guards declined preparation"}
    choice = core._set_choice(snapshot, pair_plan, op)
    algorithm = ("exact requested entries of the binary incidence Gram matrix"
                 if choice["representation"] in ("inverted", "hybrid")
                 else "invocation-local shared identifiers and fused pairwise algebra")
    return {**result, **choice, "dispatch_mode": "precompiled:prepared-set-algebra",
            "transformation": algorithm,
            "reason": "Complete set batch uses the precompiled Zig algebra kernel"}
