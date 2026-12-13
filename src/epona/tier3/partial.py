"""A single scalar entry block with an empty-stack exit to the original code."""
import dis

from epona.tier3.bytecode_frontend import NormInst, normalize_bytecode
from epona.tier3.lifter import LiftError, lift_code_to_ir
from epona.tier3.optimizer import optimize_ir
from epona.tier3.profitability import evaluate_profitability
from epona.tier3.types import TypeKind
from epona.tier3.vm_compiler import compile_ir_to_vm_capsule


def prepare_prefix(code, args, hot):
    if (code.co_exceptiontable or code.co_freevars or code.co_cellvars
            or not 1 <= len(args) <= 8 or len(code.co_code) > 4096):
        return None
    body = normalize_bytecode(code)
    outputs = []
    depth = 0
    # Preserve all positional inputs, even if only the interpreter reads them.
    # A single assignment in slot order lets the exit omit a location map.
    for index, ins in enumerate(body):
        if ins.opname == "LOAD_FAST" and ins.arg < len(args) + len(outputs):
            depth += 1
        elif ins.opname == "LOAD_CONST" and type(ins.argval) is float:
            depth += 1
        elif ins.opname == "BINARY_OP" and ins.argrepr in ("+", "-", "*", "/") and depth >= 2:
            depth -= 1
        elif ins.opname == "STORE_FAST":
            if (depth != 1 or ins.arg != len(args) + len(outputs) or len(outputs) == 16
                    or body[index - 1].opname != "BINARY_OP"):
                return None  # Copies would require preserving object identity.
            outputs.append(ins.arg)
            depth = 0
        elif ins.opname == "LOAD_GLOBAL" and ins.push_null and outputs and depth == 0:
            break
        elif index != 0 or ins.opname != "NOP":
            return None
    else:
        return None
    if any(i.opcode in dis.hasjrel or i.opcode in dis.hasjabs for i in dis.get_instructions(code)):
        return None

    # A synthetic IR return exports a snapshot. Never generate or run Python
    # bytecode. The ordinary CFG, definite-init and SSA passes check this block.
    region = body[:index]
    region.extend(NormInst(-1, "LOAD_FAST", slot, code.co_varnames[slot]) for slot in outputs)
    region.extend((NormInst(-1, "BUILD_TUPLE", len(outputs)), NormInst(-1, "RETURN_VALUE")))
    try:
        ir = lift_code_to_ir(code, (TypeKind.F64,) * len(args), region=region)
    except LiftError:
        return None
    optimize_ir(ir)
    cost = evaluate_profitability(
        ir, args, path="kernel", call_count=max(1024, hot),
        prefix_constants=sum(i.opname == "LOAD_CONST" for i in region),
    )
    if not cost.admit or cost.utility_ns <= 0:
        return None
    capsule = compile_ir_to_vm_capsule(ir, resume_byte=ins.offset)
    if capsule is None:
        return None
    return capsule, ins.offset, len(outputs)
