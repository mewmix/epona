"""Exclusive-CPU and admission attribution profiler for Campaign B (Runtime Coverage).

Runs two strictly separated passes per pyperformance benchmark:
  1. Uninstrumented stock `cProfile(time.process_time)` to rank functions by
     exclusive (self) CPU time rather than call count.
  2. Separate Epona admission diagnostic run (`admission_diagnostics=True`) to
     map each top exclusive-CPU code object to its exact admission stage,
     unnecessary-hooking waste, rejection cause, and partial-region eligibility.
"""

from __future__ import annotations

import cProfile
import dis
import gc
import json
import os
import pstats
import runpy
import sys
import time
from pathlib import Path

ZERO_HIT = ["richards", "deltablue", "nbody", "json_loads", "float", "nqueens"]
ALL_GENERAL = ["spectral_norm", "django_template"] + ZERO_HIT


def _bench_root() -> Path:
    import pyperformance
    return Path(pyperformance.__file__).parent / "data-files/benchmarks"


def _run_workload(name: str):
    root = _bench_root()
    if name == "django_template":
        import django
        import django.conf
        if not django.conf.settings.configured:
            django.conf.settings.configure(TEMPLATES=[{
                "BACKEND": "django.template.backends.django.DjangoTemplates",
            }])
            django.setup()

    mod = runpy.run_path(str(root / f"bm_{name}/run_benchmark.py"))

    class DirectRunner:
        def bench_func(self, _name, fn, *args):
            # Run enough iterations for accurate CPU attribution
            reps = 2000 if name == "json_loads" else 30 if name == "deltablue" else 5
            for _ in range(reps):
                fn(*args)

        def bench_time_func(self, _name, fn, *args):
            reps = 10 if name == "deltablue" else 3
            fn(reps, *args)

    runner = DirectRunner()
    if name == "richards":
        r = mod["Richards"]()
        for _ in range(2):
            r.run(1)
    elif name == "deltablue":
        for _ in range(10):
            mod["delta_blue"](100)
    elif name == "nbody":
        mod["bench_nbody"](3, "sun", 20000)
    elif name == "json_loads":
        import json as _json
        objs = (_json.dumps(mod["DICT"]), _json.dumps(mod["TUPLE"]), _json.dumps(mod["DICT_GROUP"]))
        for _ in range(500):
            mod["bench_json_loads"](objs)
    elif name == "float":
        for _ in range(2):
            mod["benchmark"](100000)
    elif name == "nqueens":
        for _ in range(3):
            mod["bench_n_queens"](8)
    elif name == "spectral_norm":
        for _ in range(2):
            mod["bench_spectral_norm"](1)
    elif name == "django_template":
        mod["bench_django_template"](runner, 100)
    else:
        raise ValueError(name)
    return mod


def _analyze_partial_potential(code) -> dict:
    """Analyze a code object's bytecode for straight-line scalar prefix vs loop/object structure."""
    if code is None:
        return {"supported_ops": 0, "total_ops": 0, "prefix_ops": 0, "has_loop": False, "blockers": []}
    insns = list(dis.get_instructions(code))
    blockers = []
    scalar_prefix = 0
    in_prefix = True
    has_loop = False
    obj_ops = 0
    call_ops = 0
    supported_scalar = {
        "RESUME", "LOAD_FAST", "LOAD_FAST_CHECK", "LOAD_FAST_BORROW", "LOAD_FAST_LOAD_FAST",
        "LOAD_FAST_BORROW_LOAD_FAST_BORROW", "STORE_FAST", "STORE_FAST_STORE_FAST",
        "STORE_FAST_LOAD_FAST", "LOAD_CONST", "LOAD_SMALL_INT", "BINARY_OP", "UNARY_NEGATIVE",
        "UNARY_INVERT", "COMPARE_OP", "POP_TOP", "COPY", "SWAP", "NOP", "CACHE",
    }
    for ins in insns:
        op = ins.opname
        if op in ("FOR_ITER", "JUMP_BACKWARD", "JUMP_BACKWARD_NO_INTERRUPT"):
            has_loop = True
        if "ATTR" in op or op in ("LOAD_METHOD", "LOAD_SUPER_ATTR"):
            obj_ops += 1
        if op in ("CALL", "CALL_KW", "CALL_FUNCTION_EX"):
            call_ops += 1
        if in_prefix:
            if op in supported_scalar:
                scalar_prefix += 1
            else:
                in_prefix = False
                blockers.append(f"prefix_stop:{op}({ins.argrepr})")
        elif len(blockers) < 4 and op not in supported_scalar:
            tag = f"{op}({ins.argrepr})" if ins.argrepr else op
            if tag not in blockers:
                blockers.append(tag)
    return {
        "total_ops": len(insns),
        "prefix_ops": scalar_prefix,
        "has_loop": has_loop,
        "obj_ops": obj_ops,
        "call_ops": call_ops,
        "is_generator": bool(code.co_flags & 0x20),
        "blockers": blockers,
    }


def profile_stock(name: str) -> dict:
    prof = cProfile.Profile(time.process_time)
    prof.enable()
    _run_workload(name)
    prof.disable()
    stats = pstats.Stats(prof)
    total_cpu = stats.total_tt or 1e-9
    rows = []
    for (filename, lineno, funcname), (cc, nc, tt, ct, _) in stats.stats.items():
        short = filename.split("benchmarks/")[-1] if "benchmarks/" in filename else filename.split("site-packages/")[-1]
        rows.append({
            "file": short,
            "full_file": filename,
            "line": lineno,
            "name": funcname,
            "calls": nc,
            "prim_calls": cc,
            "own_s": tt,
            "own_pct": 100.0 * tt / total_cpu,
            "cum_s": ct,
            "cum_pct": 100.0 * ct / total_cpu,
        })
    rows.sort(key=lambda r: -r["own_s"])
    return {"workload": name, "total_cpu_s": total_cpu, "top": rows[:25]}


def profile_admission(name: str, enable_partial: bool = False) -> dict:
    import types
    import epona
    from epona.native_loader import hook
    from epona.tier3.admission import report as adm_report

    with epona.install(
        enable_zig_jit=False,
        admission_diagnostics=True,
        enable_partial_execution=enable_partial,
    ) as rt:
        _keep_mod = _run_workload(name)
        st = rt.stats()

        # Collect all code objects defined in the benchmark module
        codes = {}
        seen_objs = set()

        def _collect_code(obj):
            oid = id(obj)
            if oid in seen_objs:
                return
            seen_objs.add(oid)
            if type(obj) is types.CodeType:
                if f"bm_{name}" in (obj.co_filename or ""):
                    codes[(obj.co_filename, obj.co_firstlineno, obj.co_name)] = obj
                    for c in obj.co_consts:
                        if type(c) is types.CodeType:
                            _collect_code(c)
            elif isinstance(obj, types.FunctionType):
                _collect_code(obj.__code__)
            elif isinstance(obj, (staticmethod, classmethod)):
                _collect_code(obj.__func__)
            elif isinstance(obj, property):
                for fn in (obj.fget, obj.fset, obj.fdel):
                    if fn is not None:
                        _collect_code(fn)
            elif isinstance(obj, type):
                for v in obj.__dict__.values():
                    _collect_code(v)

        for val in _keep_mod.values():
            _collect_code(val)

        recs_by_code = {}
        for rec in rt.telemetry.tier3_compilations:
            recs_by_code.setdefault((rec.filename, rec.lineno), []).append(rec)

        admissions = []
        hooked_zero_hit = 0
        hooked_observed_calls = 0
        for (fn, line, cname), code in codes.items():
            native = hook.admission_status(code)
            recs = recs_by_code.get((fn, line), [])
            rep = adm_report(native, recs)
            partial_info = _analyze_partial_potential(code)
            if "hooked" in rep["events"] and rep["native_hits"] == 0:
                hooked_zero_hit += 1
                hooked_observed_calls += rep["observed_calls"]
            admissions.append({
                "file": fn.split("benchmarks/")[-1],
                "line": line,
                "name": cname,
                "qualname": getattr(code, "co_qualname", cname),
                "stage": rep["stage"],
                "events": rep["events"],
                "observed_calls": rep["observed_calls"],
                "native_hits": rep["native_hits"],
                "guard_fails": rep["guard_fails"],
                "static_reason": rep.get("static_reason"),
                "opcode": rep.get("opcode"),
                "attribute": rep.get("attribute"),
                "spec_reasons": [s["reason"] for s in rep["specialization"]],
                "partial_analysis": partial_info,
            })

    return {
        "workload": name,
        "tier1_hits": st["tier1"]["hits"],
        "tier3_eval_calls": st["tier3"]["eval_calls"],
        "tier3_native_hits": st["tier3"]["native_hits"],
        "tier3_compile_triggers": st["tier3"]["compile_triggers"],
        "tier3_rejected": st["tier3"]["rejected"],
        "hooked_zero_hit_funcs": hooked_zero_hit,
        "hooked_zero_hit_calls": hooked_observed_calls,
        "admissions": admissions,
    }


def main():
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "1"))})
    mode = sys.argv[1]
    name = sys.argv[2]
    if mode == "stock":
        print(json.dumps(profile_stock(name)))
    elif mode == "admission":
        print(json.dumps(profile_admission(name, enable_partial=False)))
    elif mode == "partial":
        print(json.dumps(profile_admission(name, enable_partial=True)))
    else:
        raise ValueError(mode)


if __name__ == "__main__":
    main()
