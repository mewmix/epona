"""Stock CPU census followed by a separate late-install admission probe."""
import cProfile
from collections import Counter, defaultdict
import dis
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from portfolio import PYTHON, LIBRARIES, CONTROLS, setup


def shape(value):
    if type(value) in (tuple, list) and value:
        return type(value).__name__ + "[" + type(value[0]).__name__ + "]"
    return type(value).__name__


def reason(state, ops, shapes):
    stage = state["stage"]
    if stage in ("native_execution", "dependency_guard_failed", "unsupported_call_shape",
                 "unprofitable", "unsupported_argument_types", "below_hotness_threshold"):
        return stage
    if "RETURN_GENERATOR" in ops or "PUSH_EXC_INFO" in ops:
        return "control_flow"
    if "STORE_ATTR" in ops or "LOAD_ATTR" in ops:
        return "attribute_or_method"
    if "KW_NAMES" in ops or "CALL_FUNCTION_EX" in ops:
        return "call_shape"
    if len(shapes) > 1:
        return "multiple_input_shapes"
    if state.get("opcode") or stage == "unsupported_opcode":
        return "unsupported_bytecode"
    return stage


def profile(name, on):
    fn, args = setup(name)
    fn(*args)
    calls = 40 if name.startswith("ethereum-") else 1
    profiler = cProfile.Profile(timer=time.process_time)
    profiler.enable()
    for _ in range(calls):
        fn(*args)
    profiler.disable()
    entries = sorted(profiler.getstats(), key=lambda e: -e.inlinetime)
    shapes = defaultdict(set)

    def observe(frame, event, arg):
        code = frame.f_code
        if event == "call" and len(shapes[code]) < 4:
            local = frame.f_locals
            shapes[code].add(",".join(shape(local[k]) for k in code.co_varnames[:code.co_argcount]
                                       if k in local))

    sys.setprofile(observe)
    try:
        fn(*args)
    finally:
        sys.setprofile(None)

    import epona
    options = {"enable_record_loops": True, "enable_normalized_convolution": True} if on else {}
    rows = []
    with epona.install(enable_zig_jit=False, admission_diagnostics=True, **options) as runtime:
        for _ in range(5):
            fn(*args)
        for entry in entries:
            code = entry.code
            row = dict(cpu_ms=1000 * entry.inlinetime / calls, calls=entry.callcount / calls)
            if isinstance(code, str):
                row.update(fn=code, reason="builtin_or_extension")
            else:
                state = runtime.tier3.admission(code)
                ops = Counter(i.opname for i in dis.get_instructions(code))
                quick = code._co_code_adaptive
                adaptive = Counter(dis._all_opname[quick[i.offset]] for i in dis.get_instructions(code))
                row.update(fn=f"{Path(code.co_filename).name}:{code.co_firstlineno}:{code.co_qualname}",
                           ops=ops, adaptive=adaptive, shapes=sorted(shapes[code]),
                           reason=reason(state, ops, shapes[code]), admission=state)
            rows.append(row)
    return rows


def heatmap(data):
    totals = defaultdict(Counter)
    for case, rows in data.items():
        for row in rows:
            for axis, values in (("reason", [row["reason"]]), ("opcode", row.get("ops", ())),
                                 ("representation", row.get("shapes", ()))):
                for key in values:
                    totals[axis, key][case] += row["cpu_ms"]
    return [{"axis": axis, "label": key, "total_ms": counts.total(), "ms": counts}
            for (axis, key), counts in sorted(totals.items(), key=lambda p: -p[1].total())]


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        print(json.dumps(profile(sys.argv[2], "--on" in sys.argv)))
    else:
        data = {}
        for name in PYTHON + LIBRARIES + CONTROLS:
            print(name, flush=True)
            output = subprocess.check_output([sys.executable, __file__, "worker", name, *sys.argv[2:]],
                                             env=dict(os.environ, PYTHONHASHSEED="0"))
            data[name] = json.loads(output)
        with gzip.open(sys.argv[1], "wt") as f:
            json.dump(dict(functions=data, heatmap=heatmap(data)), f)
