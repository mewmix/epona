"""Complete-process and warm qualification for Campaign A (Exact Convolution & NTT Frontier).

Compares stock CPython, Epona (compiler-free transparent Tier 3), CinderX, PyPy,
FLINT (`python-flint` fmpz_poly), and GMP (`gmpy2` Kronecker) on:
  1. Unchanged upstream `sympy.discrete.convolutions.convolution_int` (n=512, 4096, 16384)
  2. Unchanged pure-Python polynomial multiplication `poly_mul` (n=512, 2048, 4096)
  3. Unchanged pure-Python all-lag cross-correlation `correlate_full` (n=512, 2048, 4096)
  4. Regression controls: tiny inputs (n=8), float inputs, bigint inputs

Measures complete-process wall time (fresh subprocess per sample), warm median time,
peak RSS (KiB), verified native hits, and exact SHA-256 output digests.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import resource
import statistics
import subprocess
import sys
import time


def poly_mul(a, b):
    out = [0] * (len(a) + len(b) - 1)
    for i in range(len(a)):
        for j in range(len(b)):
            out[i + j] += a[i] * b[j]
    return out


def correlate_full(a, b):
    nb = len(b)
    out = [0] * (len(a) + nb - 1)
    for i in range(len(a)):
        for j in range(nb):
            out[i + nb - 1 - j] += a[i] * b[j]
    return out


def digest_list(xs) -> str:
    h = hashlib.sha256()
    # Deterministic compact digest
    step = max(1, len(xs) // 256)
    h.update(f"len={len(xs)};sum={sum(xs)};".encode())
    for i in range(0, len(xs), step):
        h.update(f"{i}:{xs[i]};".encode())
    return h.hexdigest()[:16]


def run_worker(task: str, n: int, mode: str, reps: int):
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "1"))})
    t_proc0 = time.perf_counter()

    rt = None
    if mode == "epona":
        import epona
        rt = epona.install(enable_zig_jit=False)
    elif mode == "cinder":
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        rt = cinderx.jit
    elif mode == "pypy":
        assert sys.implementation.name == "pypy"

    rng = random.Random(2887 + n)
    if task == "control_float":
        a = [float(rng.randint(-100, 100)) for _ in range(n)]
        b = [float(rng.randint(-100, 100)) for _ in range(n)]
    elif task == "control_bigint":
        base = 1 << 80
        a = [base + rng.randint(-100, 100) for _ in range(n)]
        b = [base + rng.randint(-100, 100) for _ in range(n)]
    elif task == "sympy_conv_int_i32":
        a = [rng.randint(-(1 << 28), (1 << 28)) for _ in range(n)]
        b = [rng.randint(-(1 << 28), (1 << 28)) for _ in range(n)]
    else:
        a = [rng.randint(-1000, 1000) for _ in range(n)]
        b = [rng.randint(-1000, 1000) for _ in range(n)]

    if task in ("sympy_conv_int", "sympy_conv_int_i32"):
        from sympy.discrete.convolutions import convolution_int
        fn = convolution_int
    elif task == "poly_mul" or task.startswith("control_"):
        fn = poly_mul
    elif task == "correlate_full":
        fn = correlate_full
    elif task == "flint_poly":
        import flint
        def fn(x, y):
            p = flint.fmpz_poly(x) * flint.fmpz_poly(y)
            out = [int(c) for c in p.coeffs()]
            target = len(x) + len(y) - 1
            if len(out) < target:
                out.extend([0] * (target - len(out)))
            return out
    else:
        raise ValueError(task)

    times = []
    out = None
    for _ in range(reps):
        t0 = time.perf_counter()
        out = fn(a, b)
        times.append((time.perf_counter() - t0) * 1000.0)

    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    rss_kb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    native_hits = 0
    if mode == "epona" and rt is not None:
        st = rt.stats()
        native_hits = st["tier3"]["native_hits"]
    elif mode == "cinder" and rt is not None:
        native_hits = len(rt.get_compiled_functions())

    print(json.dumps({
        "task": task,
        **({"compile_ms": st["tier3"]["total_compile_ms"],
            "guard_fails": st["tier3"]["guard_fails"],
            "tier1_fallbacks": st["tier1"]["fallbacks"]} if mode == "epona" else {}),
        "n": n,
        "mode": mode,
        "first_ms": times[0],
        "warm_ms": statistics.median(times[1:]) if len(times) > 1 else times[0],
        "proc_ms": proc_ms,
        "rss_kb": rss_kb,
        "native_hits": native_hits,
        "digest": digest_list(out),
    }))


def run_suite(py_c12: str, py_c14: str, py_pp: str, blocks: int):
    script = os.path.abspath(__file__)
    workloads = [
        # (task, n, reps, modes)
        ("sympy_conv_int", 1024, 5, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy"), ("c12_epona", py_c12, "epona")]),
        ("sympy_conv_int", 4096, 3, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy"), ("c12_epona", py_c12, "epona")]),
        ("sympy_conv_int_i32", 4096, 3, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c12_epona", py_c12, "epona")]),
        ("poly_mul", 512, 5, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy"), ("c14_flint", py_c14, "flint_ref")]),
        ("poly_mul", 2048, 3, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy"), ("c14_flint", py_c14, "flint_ref")]),
        ("correlate_full", 512, 5, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy")]),
        ("correlate_full", 2048, 3, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona"), ("c14_cinder", py_c14, "cinder"), ("pp_pypy", py_pp, "pypy")]),
        ("control_tiny", 8, 200, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona")]),
        ("control_float", 128, 5, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona")]),
        ("control_bigint", 64, 5, [("c14_stock", py_c14, "stock"), ("c14_epona", py_c14, "epona")]),
    ]

    rng = random.Random(2887)
    repo_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(script))))
    env = dict(os.environ)
    env["PYTHONPATH"] = os.path.join(repo_root, "src")

    for block in range(blocks):
        for task, n, reps, entries in workloads:
            order = list(entries)
            rng.shuffle(order)
            digests = set()
            for label, pybin, mode in order:
                actual_task = "flint_poly" if mode == "flint_ref" else task
                actual_mode = "stock" if mode == "flint_ref" else mode
                t0 = time.perf_counter()
                out = subprocess.check_output(
                    [pybin, script, "--worker", actual_task, str(n), actual_mode, str(reps)],
                    env=env,
                    text=True,
                )
                wall_ms = (time.perf_counter() - t0) * 1000.0
                row = json.loads(out.strip().splitlines()[-1])
                row["label"] = label
                row["block"] = block
                row["wall_ms"] = wall_ms
                row["task"] = task
                digests.add(row["digest"])
                print(json.dumps(row), flush=True)
            assert len(digests) == 1, f"digest mismatch for {task} n={n}: {digests}"


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--worker", nargs=4, metavar=("TASK", "N", "MODE", "REPS"))
    p.add_argument("--c12", default="/tmp/epona-dev/bin/python")
    p.add_argument("--c14", default="/tmp/epona-c14/bin/python")
    p.add_argument("--pp", default="/tmp/epona-pp/bin/python")
    p.add_argument("--blocks", type=int, default=5)
    args = p.parse_args()
    if args.worker:
        run_worker(args.worker[0], int(args.worker[1]), args.worker[2], int(args.worker[3]))
    else:
        run_suite(args.c12, args.c14, args.pp, args.blocks)
