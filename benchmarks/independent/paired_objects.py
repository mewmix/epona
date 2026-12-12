"""Paired fixed-work runs of the supplied library fixtures without profiling."""

import argparse
import contextlib
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import random
import runpy
import subprocess
import sys
import time


ORIGINAL = Path(__file__).resolve().parent / "original/epona-random-libraries.py"
DIVERSE = ORIGINAL.with_name("epona-diverse-profile.py")
REGION_CASES = ("packets", "regex", "sensor")
CASES = ("babel", "packaging", "networkx", "pygments", *REGION_CASES)


def worker(case, mode, calls):
    region = case in REGION_CASES
    original = runpy.run_path(str(DIVERSE if region else ORIGINAL))
    start = time.perf_counter_ns()
    if mode != "stock":
        import epona

        assert epona.HOOK_AVAILABLE and epona.CORE_AVAILABLE
        options = {"enable_guarded_objects": True} if mode == "on" else {}
        if region:
            options = {"enable_ir_vm": mode != "off"}
        active = epona.install(enable_zig_jit=False, enable_disk_cache=False, **options)
    else:
        active = contextlib.nullcontext(None)
    with active as runtime:
        install_ns = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        fn = original["prepare" if region else "fixture"](case)
        setup_ns = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        initial = fn()
        first_ns = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        second = fn()
        second_ns = time.perf_counter_ns() - start
        for _ in range(2 if region else 7):
            result = fn()
        before = runtime.stats() if runtime else {}
        cpu_start = time.process_time_ns()
        start = time.perf_counter_ns()
        for _ in range(calls):
            result = fn()
        warm_ns = (time.perf_counter_ns() - start) / calls
        cpu_ns = (time.process_time_ns() - cpu_start) / calls
        after = runtime.stats() if runtime else {}
        guarded_functions = []
        if runtime:
            guarded_functions = [row for row in after["tier3"]["functions"]
                                 if "kernel:hook.guarded_lookup" in row["optimizations"]]
            if region:
                guarded_functions = after["tier3"]["functions"]
                guarded_hits = epona.hook.code_stats(fn.__code__)
            elif case == "babel":
                from babel.localedata import LocaleDataDict

                guarded_hits = epona.hook.code_stats(LocaleDataDict.__getitem__.__code__)
            else:
                guarded_hits = None
        else:
            guarded_hits = None
    assert original["digest"](initial) == original["digest"](second) == original["digest"](result)
    if region:
        return dict(case=case, mode=mode, calls=calls, first_ns=first_ns, second_ns=second_ns,
                    warm_ns=warm_ns, warm_cpu_ns=cpu_ns, setup_ns=setup_ns, install_ns=install_ns,
                    result_sha256=original["digest"](result),
                    hits=after.get("tier3", {}).get("native_hits", 0) - before.get("tier3", {}).get("native_hits", 0),
                    functions=guarded_functions, code_stats=guarded_hits)
    hits = {k: v - original["counts"](before)[k] for k, v in original["counts"](after).items()}
    return dict(case=case, mode=mode, calls=calls, first_ns=first_ns, warm_ns=warm_ns, warm_cpu_ns=cpu_ns,
                setup_ns=setup_ns, install_ns=install_ns, result_sha256=original["digest"](result),
                library_version=version(case), hits=hits, guarded_functions=guarded_functions,
                guarded_code_stats=guarded_hits)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", choices=CASES, action="append")
    parser.add_argument("--worker", nargs=2, metavar=("CASE", "MODE"))
    parser.add_argument("--blocks", type=int, default=9)
    parser.add_argument("--calls", type=int, default=18)
    parser.add_argument("--baseline-src", type=Path)
    parser.add_argument("--candidate-src", type=Path)
    parser.add_argument("--dependencies", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--cpu", type=int)
    args = parser.parse_args()
    if min(args.blocks, args.calls) < 1:
        parser.error("blocks and calls must be positive")
    if args.worker:
        print(json.dumps(worker(*args.worker, args.calls)))
        return
    if not all((args.baseline_src, args.candidate_src, args.output)):
        parser.error("supply --baseline-src, --candidate-src and --output")
    if args.cpu is not None:
        os.sched_setaffinity(0, {args.cpu})

    cases = args.case or ["babel"]
    variants = (("stock", None), ("baseline", args.baseline_src),
                ("off", args.candidate_src), ("on", args.candidate_src))
    tasks = [(case, mode, source) for case in cases for mode, source in variants]
    rng = random.Random(14053)
    rows = []
    for block in range(args.blocks):
        rng.shuffle(tasks)
        for case, mode, source in tasks:
            paths = [path for path in (source, args.dependencies) if path is not None]
            env = dict(os.environ, PYTHONPATH=os.pathsep.join(str(path.resolve()) for path in paths),
                       PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
            command = [sys.executable, __file__, "--worker", case, mode, "--calls", str(args.calls)]
            start = time.perf_counter_ns()
            data = subprocess.check_output(command, env=env, timeout=120)
            process_ns = time.perf_counter_ns() - start
            rows.append(dict(json.loads(data), block=block, process_ns=process_ns))
    for case in cases:
        assert len({row["result_sha256"] for row in rows if row["case"] == case}) == 1, case
    report = dict(seed=14053, python=sys.version, platform=platform.platform(), cpu=args.cpu,
                  original_sha256=hashlib.sha256(ORIGINAL.read_bytes()).hexdigest(), samples=rows)
    if any(case in REGION_CASES for case in cases):
        report["diverse_sha256"] = hashlib.sha256(DIVERSE.read_bytes()).hexdigest()
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
