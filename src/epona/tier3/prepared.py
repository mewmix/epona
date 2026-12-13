"""Guarded invocation-scoped preparation for a repeated-call comprehension."""

from __future__ import annotations

import builtins
import dis
import gc
import sys
import types

from epona.native_loader import BUILTIN_RANGE, GUARD_FALLBACK, core

# CPython 3.12's PEP 709 lowering. Every operation and edge, including the
# exception cleanup, is checked before bypassing the outer Python frame.
_HEAD = ("GET_ITER", "LOAD_FAST_AND_CLEAR", "SWAP", "BUILD_LIST", "SWAP", "FOR_ITER")
_BODY = ("STORE_FAST", "PUSH_NULL", "LOAD_FAST", "LOAD_FAST", "LOAD_FAST", "BUILD_TUPLE",
         "CALL", "LIST_APPEND", "JUMP_BACKWARD", "END_FOR")
_TAIL = ("SWAP", "STORE_FAST", "RETURN_VALUE", "SWAP", "POP_TOP", "SWAP", "STORE_FAST", "RERAISE")

_MISSING = object()
_TOOLS = (0, 1, 2, 3, 4, 5)
_HEAP_TYPE = 1 << 9


def region_signature(code):
    return (code.co_code, code.co_names, code.co_exceptiontable,
            code.co_argcount, code.co_nlocals, code.co_stacksize, code.co_consts)


def collection_pending():
    # A complete batch has few live GC-tracked temporaries. Leave collection
    # and callbacks to CPython when the generation-0 threshold is close.
    threshold = gc.get_threshold()[0]
    return gc.callbacks or (threshold and gc.isenabled() and gc.get_count()[0] + 32 >= threshold)


def _region_builtins(code):
    if (sys.version_info[:2] != (3, 12) or code.co_argcount != 2 or code.co_nlocals != 3
            or code.co_freevars or code.co_cellvars or code.co_kwonlyargcount):
        return None
    instructions = tuple(dis.get_instructions(code))
    if not instructions or instructions[0].opname != "RESUME":
        return None
    pos = 1
    names = []
    while pos < len(instructions) and instructions[pos].opname == "LOAD_GLOBAL":
        ins = instructions[pos]
        if not ins.arg & 1:
            return None
        names.append(ins.argval)
        pos += 1
    if names not in (["range", "len"], ["range", "len", "list"]):
        return None
    if pos >= len(instructions) or (instructions[pos].opname, instructions[pos].arg) != ("LOAD_FAST", 1):
        return None
    end = pos + 1 + len(names)
    if tuple((ins.opname, ins.arg) for ins in instructions[pos + 1:end]) != (("CALL", 1),) * len(names):
        return None
    region = instructions[end:]
    if tuple(ins.opname for ins in region) != _HEAD + _BODY + _TAIL:
        return None
    expected = {1: 2, 2: 2, 3: 0, 4: 2, 6: 2, 8: 0, 9: 2, 10: 1, 11: 2, 12: 1,
                13: 2, 16: 2, 17: 2, 19: 2, 21: 2, 22: 2, 23: 0}
    # Offset checks also distinguish a true FOR_ITER exit from an unrelated target.
    if (any(i >= len(region) or region[i].arg != arg for i, arg in expected.items())
            or region[5].argval != region[15].offset or region[14].argval != region[5].offset):
        return None
    ex = dis.Bytecode(code).exception_entries
    if (len(ex) != 1 or (ex[0].start, ex[0].end, ex[0].target, ex[0].depth, ex[0].lasti)
            != (region[3].offset, region[16].offset, region[19].offset, 2, False)):
        return None
    return tuple(names)


def _builtin_bindings(names, namespace, builtin_namespace):
    length = builtins.len
    if (type(length) is not types.BuiltinFunctionType or length.__self__ is not builtins
            or length.__name__ != "len"):
        return None
    builtin_values = {"range": BUILTIN_RANGE, "list": type([]), "len": length}
    bindings = tuple((name, builtin_values[name]) for name in names)
    if any(namespace.get(name, builtin_namespace.get(name)) is not value for name, value in bindings):
        return None
    return bindings


def _original_builtin(name, value):
    if type(value) is types.BuiltinFunctionType:
        return value.__self__ is builtins and value.__name__ == name
    return (type(value) is type and not value.__flags__ & _HEAP_TYPE
            and value.__module__ == "builtins" and value.__name__ == name)


def _dependencies_valid(assumptions, dependencies):
    for kind, owner, key, expected in assumptions:
        if kind == "dict_val":
            if owner.get(key, _MISSING) is not expected:
                return False
        elif kind == "dict_absent":
            if key in owner:
                return False
        elif kind == "fn_code":
            if owner.__code__ is not expected:
                return False
        elif kind == "fn_globals":
            if owner.__globals__ is not expected:
                return False
        else:
            return False
    for owner, key, expected in dependencies:
        if type(owner) is types.FunctionType:
            if owner.__code__ is not expected:
                return False
        elif type(owner) is dict:
            if owner.get(key, _MISSING) is not expected:
                return False
        else:
            return False
    return True


def try_prepare(code, sample_args, namespace, builtin_namespace, *, scalar_evolution):
    """Return a guarded caller and the row IR for an eligible hot region."""
    if len(sample_args) != 2 or not hasattr(core, "vm_prepared_map"):
        return None
    fn, sequence = sample_args
    if type(fn) is not types.FunctionType or fn.__closure__ is not None:
        return None
    seq_type = type(sequence)
    if (seq_type is not list and seq_type is not tuple) or not sequence:
        return None
    # Only the prepared typed-VM path needs the type lattice. Shared
    # reduction guards remain usable without importing it.
    from epona.tier3.types import TypeKind

    kind = {
        (list, int): TypeKind.TUPLE2_I64_LIST_I64,
        (list, float): TypeKind.TUPLE2_I64_LIST_F64,
        (tuple, float): TypeKind.TUPLE2_I64_TUPLE_F64,
    }.get((seq_type, type(sequence[0])))
    if kind is None:
        return None
    names = _region_builtins(code)
    if names is None or type(namespace) is not dict or type(builtin_namespace) is not dict:
        return None
    expected_bindings = _builtin_bindings(names, namespace, builtin_namespace)
    if expected_bindings is None:
        return None

    first = _prepare_row(fn, kind, scalar_evolution)
    if first is None:
        return None
    plans = {fn: first}
    monitoring = sys.monitoring

    def run(callback, values):
        if type(callback) is not types.FunctionType or gc.callbacks:
            return GUARD_FALLBACK
        if callback not in plans:
            if len(plans) >= 4:
                return GUARD_FALLBACK
            plans[callback] = _prepare_row(callback, kind, scalar_evolution)
        plan = plans[callback]
        if plan is None or callback.__code__ is not plan[0]:
            return GUARD_FALLBACK
        if any(namespace.get(name, builtin_namespace.get(name)) is not expected
               for name, expected in expected_bindings):
            return GUARD_FALLBACK
        _, ir, capsule, watched_codes = plan
        if gc.callbacks or not _dependencies_valid(ir.lift_assumptions, ir.dependencies):
            return GUARD_FALLBACK
        # The hook already declines instrumentation on the outer function.
        for tool in _TOOLS:
            if monitoring.get_tool(tool) is not None:
                if any(monitoring.get_local_events(tool, child) for child in watched_codes):
                    return GUARD_FALLBACK
        return core.vm_prepared_map(capsule, values, True)

    return run, first[1], kind


def _prepare_row(fn, kind, scalar_evolution):
    if fn.__closure__ is not None:
        return None
    from epona.tier3.types import TypeKind
    from epona.tier3.lifter import LiftError, lift_code_to_ir
    from epona.tier3.optimizer import optimize_ir
    from epona.tier3.vm_compiler import compile_ir_to_vm_capsule

    child_code = fn.__code__
    try:
        ir = lift_code_to_ir(child_code, (kind,), fn.__globals__, fn.__builtins__, fn)
    except LiftError:
        return None
    if ir.virtual_objects:
        return None  # Requires the complete-region invocation guards.
    optimize_ir(ir)
    # The ordinary lifter resolves builtins through its input namespace. In
    # a composed region, require canonical builtin objects even when a
    # process-wide rebind predated the first observation.
    for i, (guard, _, name, _) in enumerate(ir.lift_assumptions):
        if guard == "dict_absent":
            kind_guard, _, key, value = ir.lift_assumptions[i + 1]
            if kind_guard != "dict_val" or key != name or not _original_builtin(name, value):
                return None
    if ir.return_type != TypeKind.F64 or ir.stream_inputs or ir.is_recursive:
        return None
    if any(slot.is_fresh_list for slot in ir.slots.values()):
        return None
    # Prepared rows lower to the VM's invocation-scoped sequence ABI.
    if scalar_evolution and ir.has_loop:
        from epona.tier3.scalar_evolution import reduce_evolution

        reduce_evolution(ir)
    capsule = compile_ir_to_vm_capsule(ir)
    if capsule is None:
        return None
    watched_codes = {child_code}
    watched_codes.update(expected for kind, _, _, expected in ir.lift_assumptions if kind == "fn_code")
    return child_code, ir, capsule, watched_codes
