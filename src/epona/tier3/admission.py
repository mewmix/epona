"""Opt-in admission reporting. Profiling and accelerated execution run separately."""

import dis


# Ordered to match the native ADMISSION_* bitmap.
_EVENTS = (
    "screened", "excluded_module", "structural_rejection", "compiler_free_policy",
    "hooked", "unsupported_call_shape", "unsupported_argument_types", "compile_triggered",
    "dependency_guard_failed", "foreign_vectorcall",
)


def _decision_stage(reason):
    category, _, message = reason.partition("]")
    if category == "[observed_type":
        if "argument types" in message:
            return "unsupported_argument_types"
        if "unsupported opcode" in message or "unsupported bytecode" in message:
            return "unsupported_opcode"
        if "unsupported global" in message or "shadowed" in message:
            return "unsupported_global_binding"
        if "type" in message or "local" in message or "stack merge" in message:
            return "unsupported_local_or_operand"
        return "unsupported_operation"
    return {
        "[permanent_code": "unsupported_operation", "[unprofitable": "unprofitable",
        "[dependency_guard": "dependency_guard_failed", "[budget_exhausted": "compilation_budget",
        "[missing_compiler": "no_backend", "[vm_unsupported": "no_backend",
        "[transient_compile": "compiler_error", "[transient_lift": "lift_error",
    }.get(category, "rejected")


def report(native, records):
    native = dict(native)
    flags = native.pop("flags")
    events = [event for i, event in enumerate(_EVENTS) if flags & (1 << i)]
    opcode = native.pop("opcode")
    if opcode >= 0:
        native["opcode"] = dis.opname[opcode]
    if native["native_hits"]:
        stage = "native_execution"
    elif records:
        last = records[-1]
        stage = _decision_stage(last.reason) if last.tier == "rejected" else "attached_without_native_execution"
    elif "dependency_guard_failed" in events:
        stage = "dependency_guard_failed"
    elif "compile_triggered" in events:
        stage = "deferred_specialization"
    elif "unsupported_argument_types" in events:
        stage = "unsupported_argument_types"
    elif "unsupported_call_shape" in events and not native["observed_calls"]:
        stage = "unsupported_call_shape"
    elif "hooked" in events or native["observed_calls"]:
        observed = native["observed_calls"]
        if not observed:
            stage = "hooked_without_observed_call"
        elif observed < native["threshold"]:
            stage = "below_hotness_threshold"
        else:
            stage = "observed_without_specialization"
    else:
        stage = next((ev for ev in events if ev != "screened"),
                     "screened_without_observed_call" if events else "never_considered")
    return dict(native, stage=stage, events=events, specialization=[
        {"tier": r.tier, "reason": r.reason, "arg_types": list(r.arg_types),
         "optimizations": list(r.optimizations), "compile_ms": r.compile_ms} for r in records
    ])
