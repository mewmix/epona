"""Invocation-scoped prepared mapping for the isolated native experiment."""

import sys
import types

from epona import GUARD_FALLBACK, core
from epona.tier3.lifter import LiftError, lift_code_to_ir
from epona.tier3.optimizer import optimize_ir
from epona.tier3.types import TypeKind
from epona.tier3.vm_compiler import compile_ir_to_vm_capsule
from epona.tier3.scalar_evolution import reduce_evolution


KINDS = {
    (list, int): TypeKind.TUPLE2_I64_LIST_I64,
    (list, float): TypeKind.TUPLE2_I64_LIST_F64,
    (tuple, float): TypeKind.TUPLE2_I64_TUPLE_F64,
}
ABSENT = object()


def unchanged(ir):
    for kind, owner, key, expected in ir.lift_assumptions:
        if kind == 'dict_val':
            actual = owner.get(key, ABSENT)
        elif kind == 'dict_absent':
            if key in owner:
                return False
            continue
        elif kind == 'fn_code':
            actual = owner.__code__
        elif kind == 'fn_globals':
            actual = owner.__globals__
        else:
            return False
        if actual is not expected:
            return False
    for owner, key, expected in ir.dependencies:
        if type(owner) is types.FunctionType:
            actual = owner.__code__
        elif type(owner) is dict:
            actual = owner.get(key, ABSENT)
        else:
            return False
        if actual is not expected:
            return False
    return True


class PreparedDispatch:
    def __init__(self, fallback, targets, reuse):
        self.fallback = fallback
        self.targets = frozenset(targets)
        self.reuse = reuse
        self.plans = {}
        self.batches = self.rows = self.unboxed = 0

    def __call__(self, fn, values):
        # The pilot is for explicitly selected pure lifted functions. Exact
        # containers prevent user-defined iteration and length behavior.
        if (type(fn) is not types.FunctionType or fn not in self.targets or
                type(values) not in (list, tuple) or not values or len(values) > 4096 or
                sys.gettrace() is not None or sys.getprofile() is not None):
            return self.fallback(fn, values)
        kind = KINDS.get((type(values), type(values[0])))
        if kind is None:
            return self.fallback(fn, values)
        key = fn, kind
        if key not in self.plans:
            self.plans[key] = self._prepare(fn, kind)
        plan = self.plans[key]
        if plan is None or plan[0] is not fn.__code__ or not unchanged(plan[1]):
            return self.fallback(fn, values)
        result = core.vm_prepared_map(plan[2], values, self.reuse)
        if result is GUARD_FALLBACK:
            return self.fallback(fn, values)
        self.batches += 1
        count = len(result)
        self.rows += count
        self.unboxed += count if self.reuse else count * count
        return result

    @staticmethod
    def _prepare(fn, kind):
        code = fn.__code__
        try:
            ir = lift_code_to_ir(code, (kind,), fn.__globals__, fn.__builtins__, fn)
        except LiftError:
            return None
        optimize_ir(ir)
        if ir.return_type != TypeKind.F64 or ir.stream_inputs or ir.is_recursive:
            return None
        reduce_evolution(ir)
        cap = compile_ir_to_vm_capsule(ir)
        if cap is None:
            return None
        return code, ir, cap
