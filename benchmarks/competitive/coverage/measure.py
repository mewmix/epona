"""Fresh randomized blocks. Keep detailed timing in separate diagnostic workers."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import time

from portfolio import PYTHON, LIBRARIES, CONTROLS, PORTABLE, setup


def worker(case, mode, diagnostic):
    runtime = None
    start = time.perf_counter_ns()
    if mode == "cinder":
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        assert cinderx.jit.is_enabled()
    elif mode == "pypy":
        assert sys.implementation.name == "pypy"
    elif mode not in ("stock", "stock314"):
        import epona
        assert epona.HOOK_AVAILABLE and epona.CORE_AVAILABLE
        flags = {"enable_record_loops": True, "enable_normalized_convolution": True} if mode == "on" else {}
        if "QUALIFY_FLAGS" in os.environ:
            flags = json.loads(os.environ["QUALIFY_FLAGS"])
        runtime = epona.install(enable_zig_jit=False, enable_disk_cache=False,
                                telemetry_level=3 if diagnostic else 1, **flags)
    install = time.perf_counter_ns() - start
    suite = os.getenv("QUALIFY_SUITE", "frozen")
    if suite in ("holdout", "objects") and not case.startswith("pyperf_"):
        from holdout import setup as fixture
        fn, args = fixture(case)
    else:
        fn, args = setup(case)
    calls = 100 if case.startswith("ethereum-") else 20 if case in PYTHON[:8] else 3

    if suite == "steady":
        calls = 30
    elif suite != "frozen":
        calls = 20 if case.startswith("pyperf_") else 50

    def counters():
        stats = runtime.stats()
        t3 = stats["tier3"]
        return dict(**(epona.hook._ovm_stats() if hasattr(epona.hook, "_ovm_stats") else {}),
                    hits=stats["summary"]["total_native_hits"], tier1=stats["tier1"]["hits"],
                    tier2=stats["tier2"]["hits"], kernel_times=sum(
                        epona.hook.code_stats(code)["total_native_ns"]
                        for code in list(runtime.tier3._specialized_codes.values())),
                    **{k: t3[k] for k in ("native_hits", "guard_fails", "compile_triggers",
                                          "total_compile_ms", "rejected", "eval_calls", "cache_hits",
                                          "kernel_matches", "vm_compiled", "zig_compiled")})

    start = time.perf_counter_ns()
    first = fn(*args)
    first_ns = time.perf_counter_ns() - start
    for _ in range(10 if suite == "steady" else 5):
        fn(*args)
    if diagnostic:
        before = counters()
    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    for _ in range(calls):
        last = fn(*args)
    warm = time.perf_counter_ns() - start
    cpu_ns = time.process_time_ns() - cpu
    result = dict(version=sys.version.split()[0], calls=calls, install_ns=install, first_ns=first_ns,
                  warm_ns=warm/calls, cpu_ns=cpu_ns/calls, rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if runtime:
        if diagnostic:
            after = counters()
            result["functions"] = runtime.stats()["tier3"]["functions"]
            result["libraries"] = runtime.stats()["tier1"]["by_kernel_hits"]
            result.update(total=after, warm={k: v-before[k] for k, v in after.items()})
        else:
            stats = runtime.stats()
            result.update(hits=stats["summary"]["total_native_hits"], guards=stats["tier3"]["guard_fails"])
        epona.uninstall()
    if mode == "cinder":
        result.update(compiled=len(cinderx.jit.get_compiled_functions()))
    digest = lambda v: hashlib.sha256(repr(v).encode()).hexdigest()
    result.update(first_digest=digest(first), digest=digest(last))
    if case == "polars":
        result.update(_polars_semantic(first, last))
    return result


def _polars_semantic(first, last):
    import math
    samples = [[] for _ in range(40)]
    rng = random.Random(3024)
    for _ in range(12000):
        samples[rng.randrange(40)].append(rng.random() * 80)
    ref = [math.fsum(xs) / len(xs) for xs in samples]

    def check(data):
        ok = (isinstance(data, list) and len(data) == 40
              and all(isinstance(r, dict) and tuple(r.keys()) == ("hours", "rate")
                      and r["hours"] == i and isinstance(r["rate"], float)
                      for i, r in enumerate(data)))
        if not ok:
            return False, float("inf"), []
        vals = [r["rate"] for r in data]
        err = max(abs(v - ref[i]) for i, v in enumerate(vals))
        return err <= 1e-12, err, vals

    ok1, err1, v1 = check(first)
    ok2, err2, v2 = check(last)
    return dict(semantic_parity=bool(ok1 and ok2),
                polars_max_err=max(err1, err2),
                polars_first=v1, polars_last=v2)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument("--diagnostic", action="store_true")
    parser.add_argument("--blocks", type=int, default=3)
    parser.add_argument("--seed", type=int, default=3024)
    parser.add_argument("--main")
    parser.add_argument("--wheel")
    parser.add_argument("--candidate")
    parser.add_argument("--pypy")
    parser.add_argument("--pure")
    parser.add_argument("--cx")
    parser.add_argument("--cases", nargs="+")
    parser.add_argument("--output")
    p = parser.parse_args()
    if p.worker:
        print(json.dumps(worker(*p.worker, p.diagnostic)))
        return
    rng = random.Random(p.seed)
    engines = {"stock": (sys.executable, "")}
    for mode, path in (("main", p.main), ("wheel", p.wheel), ("off", p.candidate), ("on", p.candidate)):
        if path:
            engines[mode] = sys.executable, path
    if p.cx:
        engines.update(stock314=(p.cx, ""), cinder=(p.cx, ""))
    if p.pypy:
        engines.update(pypy=(p.pypy, p.pure))
    cases = p.cases or (PORTABLE if p.cx or p.pypy else PYTHON + LIBRARIES + CONTROLS)
    with gzip.open(p.output, "wt") as output:
        for block in range(p.blocks):
            tasks = [(c, e) for c in cases for e in engines
                     if not p.diagnostic or e in ("main", "wheel", "off", "on")]
            rng.shuffle(tasks)
            for case, mode in tasks:
                exe, path = engines[mode]
                command = [exe, __file__, "--worker", case, mode]
                if p.diagnostic:
                    command.append("--diagnostic")
                env = dict(os.environ, PYTHONPATH=path, PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1",
                           POLARS_MAX_THREADS="1")
                start = time.perf_counter_ns()
                data = subprocess.check_output(command, env=env, timeout=180)
                elapsed = time.perf_counter_ns() - start
                row = dict(json.loads(data), process_ns=elapsed, case=case, mode=mode, block=block)
                print(json.dumps(row), file=output, flush=True)
                print(block, case, mode, row["digest"][:8], flush=True)


if __name__ == "__main__":
    main()
