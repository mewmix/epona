"""Fresh-worker process and warm CPU measurements for the partial execution study."""
import hashlib
import json
import os
import random
import resource
import subprocess
import sys
import time


def control(values, n):
    total = 0
    for i in range(n):
        if values:
            total += (values[-1] ^ i)
        else:
            total -= i
    return total


def unsupported(item):
    return item.get("x") + 1


def scalar(count):
    # Dynamic Python call is intentionally opaque to whole-function lowering.
    ns = {"finish": lambda a: a}
    expr = "a" + " + b" * (count - 1)
    exec(f"def step(a, b):\n    x = ({expr}) / b\n    return finish(x)", ns)
    return ns["step"]


def workload(name):
    if name in ("water", "leaf"):
        from chemicals import iapws
        fn = iapws.iapws97_region3_rho if name == "water" else iapws.iapws97_region3_n
        points = [(649. + i * .01, 22.6e6) for i in range(6)]
        assert all(iapws.iapws97_region_3(*p) == iapws.REGION_3N for p in points)
        return fn, points, 240000
    if name == "complete":
        return control, [([1, 2, 3], 4096)], 1500
    if name == "unsupported":
        return unsupported, [({"x": 4},)], 1500000
    return scalar(int(name)), [(2., 3.)], 60000


def worker(engine, case):
    fn, args, count = workload(case)
    runtime = hook = None
    if engine == "cinder":
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        assert cinderx.jit.is_enabled()
    elif engine in ("baseline", "off", "on", "timed"):
        import epona
        from epona.native_loader import hook
        options = {} if engine == "baseline" else {"enable_partial_execution": engine != "off"}
        runtime = epona.install(enable_zig_jit=False, measure_native_time=engine == "timed", **options)

    def stats():
        if not hook:
            return {}
        return {**hook.get_stats(), **(hook.partial_stats() if hasattr(hook, "partial_stats") else {})}

    start = time.perf_counter_ns()
    first = fn(*args[0])
    first_ns = time.perf_counter_ns() - start
    start = time.perf_counter_ns()
    for _ in range(1024 if case != "complete" else 8):
        fn(*args[0])
    admission_ns = time.perf_counter_ns() - start
    checks = [fn(*p) for p in args]
    before = stats()
    cpu = time.process_time_ns()
    start = time.perf_counter_ns()
    for i in range(count):
        last = fn(*args[i % len(args)])
    wall = time.perf_counter_ns() - start
    cpu = time.process_time_ns() - cpu
    after = stats()
    deltas = {k: after[k] - v for k, v in before.items() if isinstance(v, int)}
    other = {}
    if engine == "cinder":
        other = dict(compiled=cinderx.jit.is_jit_compiled(fn),
                     compilation=cinderx.jit.get_compilation_time())
    if runtime:
        other = dict(compile_ms=runtime.telemetry.tier3_total_compile_ms,
                     decisions=[(r.qualname, r.tier, r.compile_ms, r.optimizations)
                                for r in runtime.telemetry.tier3_compilations])
        epona.uninstall()
    digest = hashlib.sha256(repr((checks, first, last)).encode()).hexdigest()
    print(json.dumps(dict(engine=engine, case=case, version=sys.version, calls=count,
                          first_ns=first_ns, admission_ns=admission_ns, digest=digest,
                          warm_ns=wall, cpu_ns=cpu, peak_kib=resource.getrusage(0).ru_maxrss,
                          counts=deltas, **other)))


def pairs():
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--baseline", required=True)
    parser.add_argument("--candidate", default="src")
    parser.add_argument("--pypy")
    parser.add_argument("--cp314")
    parser.add_argument("--blocks", type=int, default=9)
    parser.add_argument("--cases", nargs="+", default=["water", "leaf", "complete", "unsupported"])
    parser.add_argument("--engines", nargs="+", default=["stock", "baseline", "off", "on"])
    parser.add_argument("--cpu", type=int, default=1)
    opts = parser.parse_args()
    os.sched_setaffinity(0, {opts.cpu})
    rng = random.Random(17881)
    for block in range(opts.blocks):
        for case in opts.cases:
            engines = list(opts.engines)
            if case == "water" and opts.pypy:
                engines.append("pypy")
            if case == "water" and opts.cp314:
                engines.extend(["stock314", "cinder"])
            rng.shuffle(engines)
            digests = set()
            for engine in engines:
                python = {"pypy": opts.pypy, "stock314": opts.cp314, "cinder": opts.cp314}.get(engine, sys.executable)
                path = {"baseline": opts.baseline, "on": opts.candidate, "off": opts.candidate,
                        "timed": opts.candidate}.get(engine, "")
                env = dict(os.environ, PYTHONPATH=path, PYTHONHASHSEED="42", OPENBLAS_NUM_THREADS="1")
                t = time.perf_counter_ns()
                p = subprocess.run([python, __file__, "worker", engine, case],
                                   capture_output=True, text=True, env=env)
                wall = time.perf_counter_ns() - t
                if p.returncode:
                    raise RuntimeError((engine, case, p.stderr, p.stdout))
                row = json.loads(p.stdout)
                print(json.dumps(dict(row, block=block, process_ns=wall, cpu=opts.cpu)), flush=True)
                digests.add(row["digest"])
            if len(digests) != 1:
                raise ValueError((case, digests))


if __name__ == "__main__":
    if sys.argv[1:2] == ["worker"]:
        worker(*sys.argv[2:])
    else:
        pairs()
