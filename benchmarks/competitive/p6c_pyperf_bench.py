"""Checkpoint 6C paired fresh-process benchmark for unmodified pyperformance workloads
(`spectral_norm` and `fannkuch`) running compiler-free in the Zig Typed-IR VM.
"""

from __future__ import annotations

import json
import math
import os
import statistics
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS_PATH = Path(__file__).resolve().parent / "results" / "p6c-pyperf-ir-vm.json"

WORKER_CODE = r"""
import importlib.util, json, pathlib, sys, time
sys.path.insert(0, sys.argv[1])
import pyperformance

wname = sys.argv[2]
mode = sys.argv[3]
bdir = pathlib.Path(pyperformance.__file__).resolve().parent / "data-files" / "benchmarks"

def load_bench(name):
    spec = importlib.util.spec_from_file_location(f"bm_{name}", bdir / f"bm_{name}" / "run_benchmark.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

def run_workload(name):
    if name == "spectral_norm":
        m = load_bench("spectral_norm")
        def go():
            u = [1] * 130
            for _ in range(10):
                v = m.eval_AtA_times_u(u)
                u = m.eval_AtA_times_u(v)
            return sum(u)
        return go, 5
    if name == "fannkuch_8":
        m = load_bench("fannkuch")
        return (lambda: m.fannkuch(8)), 5
    if name == "fannkuch_9":
        m = load_bench("fannkuch")
        return (lambda: m.fannkuch(9)), 2
    raise ValueError(name)

if mode == "stock":
    go, iters = run_workload(wname)
    out = go()
    t0 = time.perf_counter()
    for _ in range(iters):
        out = go()
    dt = (time.perf_counter() - t0) * 1000.0 / iters
    print(json.dumps({"ms": dt, "out": out, "hits": 0, "vm": 0, "guard_fails": 0}))
else:
    import epona
    with epona.install(enable_zig_jit=False, enable_ir_vm=True) as rt:
        go, iters = run_workload(wname)
        # Warmup (2 calls so loop_threshold=2 attaches VM)
        out = go()
        out = go()
        t0 = time.perf_counter()
        for _ in range(iters):
            out = go()
        dt = (time.perf_counter() - t0) * 1000.0 / iters
        st = rt.stats()["tier3"]
    print(json.dumps({
        "ms": dt,
        "out": out,
        "hits": st["native_hits"],
        "vm": st["vm_compiled"],
        "guard_fails": st["guard_fails"],
        "native_coverage": round(st["native_coverage"], 4),
    }))
"""


def run_worker(py: str, wname: str, mode: str) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    res = subprocess.run(
        [py, "-c", WORKER_CODE, str(ROOT / "src"), wname, mode],
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return json.loads(res.stdout.strip().splitlines()[-1])


def main() -> None:
    rounds = 7
    out = {"python": sys.version, "rounds": rounds, "workloads": {}}
    for w in ("spectral_norm", "fannkuch_8", "fannkuch_9"):
        ss, es = [], []
        ref = None
        last_e = None
        for r in range(rounds):
            order = ("stock", "epona") if r % 2 == 0 else ("epona", "stock")
            for mode in order:
                d = run_worker(sys.executable, w, mode)
                if mode == "stock":
                    ss.append(d["ms"])
                    ref = d["out"]
                else:
                    es.append(d["ms"])
                    last_e = d
                    if ref is not None:
                        if isinstance(ref, float):
                            assert math.isclose(d["out"], ref, rel_tol=1e-12), f"{w}: {d['out']} != {ref}"
                        else:
                            assert d["out"] == ref, f"{w}: {d['out']} != {ref}"
        sm = statistics.median(ss)
        em = statistics.median(es)
        sp = sm / em
        out["workloads"][w] = {
            "stock_ms": round(sm, 3),
            "epona_cf_ms": round(em, 3),
            "speedup": round(sp, 2),
            "native_hits": last_e["hits"],
            "vm_compiled": last_e["vm"],
            "guard_fails": last_e["guard_fails"],
            "native_coverage": last_e["native_coverage"],
            "stock_samples_ms": [round(x, 3) for x in ss],
            "epona_samples_ms": [round(x, 3) for x in es],
        }
        print(
            f"{w:16s} stock={sm:7.2f}ms  epona_cf={em:7.2f}ms  speedup={sp:6.2f}x  "
            f"hits={last_e['hits']} vm={last_e['vm']} cov={last_e['native_coverage']:.2%}",
            flush=True,
        )
    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    RESULTS_PATH.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {RESULTS_PATH}")


if __name__ == "__main__":
    main()
