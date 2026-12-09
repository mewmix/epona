"""P0.3 Crossover (1, 2, 10, 24, 100, sustained) & P1.1 Native Boundary Breakdown benchmark.

Measures fresh-process cold-to-warm crossover points (stock CPython vs compiler-free Epona)
and warm nanosecond boundary overhead attribution across range_sum, range_affine, range_floor,
sequence_sum, and json_decode.
"""

from __future__ import annotations

import json
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RESULTS_PATH = Path(__file__).resolve().parent / "results" / "p0-3-p1-1-crossover-boundary.json"

WORKLOADS = ("range_sum", "range_affine", "range_floor", "sequence_sum", "json_decode")
CALL_COUNTS = (1, 2, 10, 24, 100)


def _make_workload(name: str):
    if name == "range_sum":
        def fn(n):
            total = 0
            for i in range(n):
                total += i
            return total
        return fn, (262144,)

    if name == "range_affine":
        def fn(start, stop, step, scale, bias, seed):
            total = seed
            for i in range(start, stop, step):
                total += scale * i + bias
            return total
        return fn, (0, 262144, 1, 3, 7, 0)

    if name == "range_floor":
        def fn(start, stop, step, slope, intercept, divisor, seed):
            total = seed
            for i in range(start, stop, step):
                total += (slope * i + intercept) // divisor
            return total
        return fn, (0, 262144, 1, 17, 5, 97, 0)

    if name == "sequence_sum":
        data = list(range(131072))
        def fn(xs):
            total = 0
            for x in xs:
                total += x
            return total
        return fn, (data,)

    if name == "json_decode":
        doc = json.dumps([
            {"id": i, "name": f"record-{i}", "active": (i % 2 == 0), "score": i * 1.25}
            for i in range(256)
        ])
        def fn(text):
            return json.loads(text)
        return fn, (doc,)

    raise ValueError(f"unknown workload: {name}")


def _worker_crossover(workload: str, calls: int, mode: str) -> dict:
    import gc

    fn, args = _make_workload(workload)
    if mode == "stock":
        gc.collect()
        t0 = time.perf_counter_ns()
        res = None
        for _ in range(calls):
            res = fn(*args)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
        return {
            "elapsed_ms": elapsed_ms,
            "checksum": len(res) if isinstance(res, list) else int(res),
            "hits": 0,
            "compile_triggers": 0,
            "fast_kernel_matches": 0,
            "lifter_imported": False,
        }

    import epona

    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False) as rt:
        gc.collect()
        t0 = time.perf_counter_ns()
        res = None
        for _ in range(calls):
            res = fn(*args)
        elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
        st = rt.stats()["tier3"]
        cs = epona.hook.code_stats(fn.__code__) or {}
        lifter_imported = "epona.tier3.lifter" in sys.modules
        return {
            "elapsed_ms": elapsed_ms,
            "checksum": len(res) if isinstance(res, list) else int(res),
            "hits": int(cs.get("hits", 0)),
            "compile_triggers": int(st.get("compile_triggers", 0)),
            "fast_kernel_matches": int(st.get("fast_kernel_matches", 0)),
            "lifter_imported": lifter_imported,
        }


def _worker_boundary() -> dict:
    import functools
    import gc
    import epona
    from epona.native_loader import core

    def noop1(x):
        return x

    def noop6(a, b, c, d, e, f):
        return a

    def noop7(a, b, c, d, e, f, g):
        return a

    fn_rs, args_rs = _make_workload("range_sum")
    fn_af, args_af = _make_workload("range_affine")
    fn_fl, args_fl = _make_workload("range_floor")
    fn_sq, args_sq = _make_workload("sequence_sum")

    def bench_ns(callable_obj, args, n_iters, rounds=7):
        # Warm up
        for _ in range(min(500, max(5, n_iters // 10))):
            callable_obj(*args)
        samples = []
        gc.collect()
        for _ in range(rounds):
            t0 = time.perf_counter_ns()
            for _ in range(n_iters):
                callable_obj(*args)
            samples.append((time.perf_counter_ns() - t0) / n_iters)
        return round(statistics.median(samples), 2)

    out = {}
    out["stock_noop1_ns"] = bench_ns(noop1, (262144,), 200_000)
    out["stock_noop6_ns"] = bench_ns(noop6, args_af, 200_000)
    out["stock_noop7_ns"] = bench_ns(noop7, args_fl, 200_000)
    out["stock_sequence_sum_us"] = round(bench_ns(fn_sq, args_sq, 30, rounds=5) / 1000.0, 2)

    # Compare old functools.partial wrapper vs direct C-ABI core call
    old_af_partial = functools.partial(core._try_affine_range_sum, ((0,), (1,), (2,), (3,), (4,), (5,)))
    old_fl_partial = functools.partial(core._try_affine_range_sum, ((0,), (1,), (2,), (3,), (4,), (5,), (6,)))
    out["old_partial_affine_ns"] = bench_ns(old_af_partial, args_af, 100_000)
    out["old_partial_floor_ns"] = bench_ns(old_fl_partial, args_fl, 100_000)

    # Epona telemetry_level=1 (default)
    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False, telemetry_level=1):
        out["epona_t1_range_sum_ns"] = bench_ns(fn_rs, args_rs, 200_000)
        out["epona_t1_range_affine_ns"] = bench_ns(fn_af, args_af, 200_000)
        out["epona_t1_range_floor_ns"] = bench_ns(fn_fl, args_fl, 100_000)
        out["epona_t1_sequence_sum_us"] = round(bench_ns(fn_sq, args_sq, 100, rounds=5) / 1000.0, 2)
        out["epona_t1_hits"] = {
            "range_sum": (epona.hook.code_stats(fn_rs.__code__) or {}).get("hits", 0),
            "range_affine": (epona.hook.code_stats(fn_af.__code__) or {}).get("hits", 0),
            "range_floor": (epona.hook.code_stats(fn_fl.__code__) or {}).get("hits", 0),
            "sequence_sum": (epona.hook.code_stats(fn_sq.__code__) or {}).get("hits", 0),
        }

    # Epona telemetry_level=0 (no counters)
    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False, telemetry_level=0):
        out["epona_t0_range_sum_ns"] = bench_ns(fn_rs, args_rs, 200_000)
        out["epona_t0_range_affine_ns"] = bench_ns(fn_af, args_af, 200_000)
        out["epona_t0_range_floor_ns"] = bench_ns(fn_fl, args_fl, 100_000)

    # Also measure core._epona_core abi3 try_sum_i64_seq vs _epona_hook fast compact sum
    out["core_abi3_sequence_sum_us"] = round(bench_ns(core.try_sum_i64_seq, args_sq, 50, rounds=5) / 1000.0, 2)
    out["meta_sizes"] = epona.hook.meta_sizes()
    return out


def _run_sub(args: list[str]) -> dict:
    env = os.environ.copy()
    env["PYTHONPATH"] = str(ROOT / "src")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), *args],
        capture_output=True,
        text=True,
        check=True,
        env=env,
    )
    return json.loads(proc.stdout.strip().splitlines()[-1])


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker-crossover":
        print(json.dumps(_worker_crossover(sys.argv[2], int(sys.argv[3]), sys.argv[4])))
        return
    if len(sys.argv) >= 2 and sys.argv[1] == "--worker-boundary":
        print(json.dumps(_worker_boundary()))
        return

    rounds = 5
    crossover_results: dict[str, dict] = {}
    print(f"=== P0.3 Crossover Benchmark ({rounds} paired fresh processes per point) ===")
    for w in WORKLOADS:
        crossover_results[w] = {}
        for calls in CALL_COUNTS:
            stock_ms = []
            epona_ms = []
            last_e = None
            for r in range(rounds):
                order = ("stock", "epona") if r % 2 == 0 else ("epona", "stock")
                pair = {}
                for mode in order:
                    pair[mode] = _run_sub(["--worker-crossover", w, str(calls), mode])
                assert pair["stock"]["checksum"] == pair["epona"]["checksum"], f"mismatch on {w}"
                stock_ms.append(pair["stock"]["elapsed_ms"])
                epona_ms.append(pair["epona"]["elapsed_ms"])
                last_e = pair["epona"]
            s_med = statistics.median(stock_ms)
            e_med = statistics.median(epona_ms)
            speedup = s_med / e_med if e_med > 0 else 0.0
            crossover_results[w][str(calls)] = {
                "stock_ms": round(s_med, 4),
                "epona_ms": round(e_med, 4),
                "speedup": round(speedup, 2),
                "stock_samples_ms": [round(x, 4) for x in stock_ms],
                "epona_samples_ms": [round(x, 4) for x in epona_ms],
                "hits": last_e["hits"],
                "compile_triggers": last_e["compile_triggers"],
                "fast_kernel_matches": last_e["fast_kernel_matches"],
                "lifter_imported": last_e["lifter_imported"],
            }
            print(
                f"  {w:14s} calls={calls:3d}: stock={s_med:8.3f} ms  epona={e_med:8.3f} ms  "
                f"speedup={speedup:8.2f}x  hits={last_e['hits']:3d}  triggers={last_e['compile_triggers']}  "
                f"lifter={last_e['lifter_imported']}"
            )

    print("\n=== P1.1 Warm Native Boundary Breakdown ===")
    boundary = _run_sub(["--worker-boundary"])
    for k, v in boundary.items():
        print(f"  {k}: {v}")

    RESULTS_PATH.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "python": sys.version,
        "crossover": crossover_results,
        "boundary": boundary,
    }
    RESULTS_PATH.write_text(json.dumps(payload, indent=2) + "\n")
    print(f"\nSaved results to {RESULTS_PATH}")


if __name__ == "__main__":
    main()
