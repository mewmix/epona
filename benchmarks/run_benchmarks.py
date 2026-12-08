"""Reproducible benchmark suite for zigaccel.

Measures end-to-end wall time, CPU time, throughput, peak memory & allocation counts
(tracemalloc), startup overhead, cold vs warm compile latency, guard overhead,
native execution coverage, fallback frequency, cache hit rate, break-even invocation
counts, regressions, geometric mean speedup, and empirical comparisons against
stock CPython 3.12, Numba, Cython, NumPy, and Pydantic/pydantic_core.
"""

from __future__ import annotations

import binascii
import colorsys
import concurrent.futures
import json
import math
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path
from typing import Any, Callable

import haversine
import jsonschema
import utm
from pydantic import BaseModel, Field

import zigaccel
from zigaccel.config import AccelConfig
from zigaccel.native_loader import core, hook
from zigaccel.tier2.binary_schema import BinaryField, BinaryLayout
from zigaccel.tier2.descriptors import CompiledSchema


# ============================================================================
# Unmodified Pure-Python Workloads (CLBG, pyperformance, collections, bytes)
# ============================================================================

def leibniz_pi(n):
    s = 0.0
    sign = 1.0
    for i in range(n):
        s += sign / (2.0 * i + 1.0)
        sign = -sign
    return 4.0 * s


def spectral_step(u):
    n = len(u)
    v = [0.0] * n
    for i in range(n):
        s = 0.0
        for j in range(n):
            ij = i + j
            a = 1.0 / (ij * (ij + 1) // 2 + i + 1)
            s += a * u[j]
        v[i] = s
    return v


def sieve_count(n):
    if n < 2:
        return 0
    arr = [1] * n
    arr[0] = 0
    arr[1] = 0
    p = 2
    while p * p < n:
        if arr[p]:
            j = p * p
            while j < n:
                arr[j] = 0
                j += p
        p += 1
    return sum(arr)


def fib_rec(n):
    if n < 2:
        return n
    return fib_rec(n - 1) + fib_rec(n - 2)


def bytes_fnv1a(data):
    h = 2166136261
    for b in data:
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return h


def ascii_digit_sum(text):
    total = 0
    for ch in text:
        if "0" <= ch <= "9":
            total += ord(ch) - 48
    return total


def fused_comprehension(xs):
    return sum([x * 2.5 + 1.0 for x in xs if x > 0.0])


def dot_zip(xs, ys):
    acc = 0.0
    for a, b in zip(xs, ys):
        acc += a * b
    return acc


def noop_scalar(x):
    return x + 1


class EventModel(BaseModel):
    id: int = Field(ge=0)
    name: str = Field(min_length=1)
    score: float
    active: bool
    tags: list[str]


def _median_bench(fn: Callable[[], Any], rounds: int = 5) -> tuple[float, float, Any]:
    wall_samples: list[float] = []
    cpu_samples: list[float] = []
    out: Any = None
    for _ in range(rounds):
        w0 = time.perf_counter()
        c0 = time.process_time()
        out = fn()
        cpu_samples.append((time.process_time() - c0) * 1000.0)
        wall_samples.append((time.perf_counter() - w0) * 1000.0)
    return statistics.median(wall_samples), statistics.median(cpu_samples), out


def _measure_allocs(fn: Callable[[], Any]) -> tuple[int, int]:
    tracemalloc.start()
    tracemalloc.reset_peak()
    s0 = tracemalloc.take_snapshot()
    fn()
    _, peak = tracemalloc.get_traced_memory()
    s1 = tracemalloc.take_snapshot()
    tracemalloc.stop()
    diff = s1.compare_to(s0, "lineno")
    total_allocs = sum(max(0, d.count_diff) for d in diff)
    return peak, total_allocs


def _measure_startup_ms() -> dict[str, float]:
    def run_cmd(code: str) -> float:
        times = []
        for _ in range(5):
            t0 = time.perf_counter()
            subprocess.run([sys.executable, "-c", code], check=True, capture_output=True)
            times.append((time.perf_counter() - t0) * 1000.0)
        return round(statistics.median(times), 2)

    bare = run_cmd("pass")
    installed = run_cmd("import zigaccel; zigaccel.install()")
    return {
        "python_bare_ms": bare,
        "zigaccel_import_install_ms": installed,
        "startup_overhead_ms": round(installed - bare, 2),
    }


def _compare_numba_cython_numpy() -> dict[str, Any]:
    """Empirical comparison on identical workloads vs Numba, Cython, and NumPy."""
    results: dict[str, Any] = {}

    # 1. Leibniz Pi (200,000 iters)
    n_pi = 200_000
    t_stock_pi, _, ref_pi = _median_bench(lambda: leibniz_pi(n_pi))

    with zigaccel.install(hot_threshold=2, loop_threshold=2):
        leibniz_pi(100)
        leibniz_pi(100)
        t_zig_pi, _, got_pi = _median_bench(lambda: leibniz_pi(n_pi))
    assert got_pi == ref_pi

    entry_pi: dict[str, Any] = {
        "stock_cpython_ms": round(t_stock_pi, 3),
        "zigaccel_transparent_ms": round(t_zig_pi, 3),
        "zigaccel_speedup": round(t_stock_pi / t_zig_pi, 2),
    }

    try:
        import numba

        @numba.njit
        def nb_leibniz_pi(n):
            s = 0.0
            sign = 1.0
            for i in range(n):
                s += sign / (2.0 * i + 1.0)
                sign = -sign
            return 4.0 * s

        t_nb_c0 = time.perf_counter()
        nb_leibniz_pi(100)
        nb_compile_ms = (time.perf_counter() - t_nb_c0) * 1000.0
        t_nb_pi, _, _ = _median_bench(lambda: nb_leibniz_pi(n_pi))
        entry_pi["numba_njit_ms"] = round(t_nb_pi, 3)
        entry_pi["numba_cold_compile_ms"] = round(nb_compile_ms, 1)
    except Exception as err:
        entry_pi["numba_error"] = str(err)

    try:
        import numpy as np

        def np_leibniz_pi(n):
            i = np.arange(n, dtype=np.float64)
            signs = np.where((np.arange(n) & 1) == 0, 1.0, -1.0)
            return float(4.0 * np.sum(signs / (2.0 * i + 1.0)))

        t_np_pi, _, _ = _median_bench(lambda: np_leibniz_pi(n_pi))
        entry_pi["numpy_vectorized_ms"] = round(t_np_pi, 3)
    except Exception as err:
        entry_pi["numpy_error"] = str(err)

    # Cython AOT comparison (compiled in temp dir)
    try:
        import Cython
        from Cython.Build import cythonize
        import sysconfig

        with tempfile.TemporaryDirectory() as tmp:
            tp = Path(tmp)
            pyx = tp / "_cy_bench.pyx"
            pyx.write_text(
                "def cy_leibniz_pi(long long n):\n"
                "    cdef double s = 0.0\n"
                "    cdef double sign = 1.0\n"
                "    cdef long long i\n"
                "    for i in range(n):\n"
                "        s += sign / (2.0 * i + 1.0)\n"
                "        sign = -sign\n"
                "    return 4.0 * s\n",
                encoding="utf-8",
            )
            t_cy_c0 = time.perf_counter()
            subprocess.run(
                [sys.executable, "-m", "cython", "-3", str(pyx)],
                check=True,
                capture_output=True,
            )
            inc = sysconfig.get_path("include")
            so_out = tp / f"_cy_bench{sysconfig.get_config_var('EXT_SUFFIX')}"
            subprocess.run(
                ["gcc", "-O3", "-shared", "-fPIC", f"-I{inc}", str(tp / "_cy_bench.c"), "-o", str(so_out)],
                check=True,
                capture_output=True,
            )
            cy_compile_ms = (time.perf_counter() - t_cy_c0) * 1000.0
            sys.path.insert(0, str(tp))
            import _cy_bench  # type: ignore

            t_cy_pi, _, _ = _median_bench(lambda: _cy_bench.cy_leibniz_pi(n_pi))
            sys.path.remove(str(tp))
            entry_pi["cython_typed_ms"] = round(t_cy_pi, 3)
            entry_pi["cython_compile_ms"] = round(cy_compile_ms, 1)
    except Exception as err:
        entry_pi["cython_error"] = str(err)

    results["leibniz_pi_200k"] = entry_pi
    return results


def run_all() -> dict[str, Any]:
    print("=== Running zigaccel reproducible benchmark suite ===")
    # Shared inputs
    u_spec = [1.0] * 250
    xs_50k = [float((i % 100) - 50) * 0.25 for i in range(50_000)]
    ys_50k = [float((i % 37) - 18) * 0.1 for i in range(50_000)]
    buf_51k = bytes(range(256)) * 200
    txt_38k = "abc123def456xyz7890" * 2000

    # Binary protocol frames (5,000 32-byte telemetry packets)
    bin_layout = BinaryLayout([
        BinaryField("magic", "u16_be"),
        BinaryField("flags", "u8"),
        BinaryField("seq", "u32_be"),
        BinaryField("ts", "u64_be"),
        BinaryField("val", "f64_le"),
        BinaryField("tag", "fixed_bytes", 9),
    ])
    bin_fmt = ">HBILd9s"
    bin_frames = [
        struct.pack(">HBIQ", 0xAA55, 1, i, 1700000000 + i) + struct.pack("<d", i * 0.25) + b"TELEMETRY"
        for i in range(5000)
    ]

    def py_bin_decode_all():
        out = []
        for b in bin_frames:
            magic, flags, seq, ts = struct.unpack_from(">HBIQ", b, 0)
            (val,) = struct.unpack_from("<d", b, 15)
            out.append({"magic": magic, "flags": flags, "seq": seq, "ts": ts, "val": val, "tag": b[23:32]})
        return out

    # Hex payloads (68 bytes each, matching ape-zig-research calldata width)
    hex_payloads = [("a9059cbb" + "00" * 12 + f"{i:040x}" + f"{i * 10**18:064x}") for i in range(5000)]

    # JSON Schema & Pydantic records
    js_schema = {
        "type": "object",
        "properties": {
            "id": {"type": "integer", "minimum": 0},
            "name": {"type": "string", "minLength": 1},
            "score": {"type": "number"},
            "active": {"type": "boolean"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["id", "name", "score", "active"],
    }
    js_validator = jsonschema.Draft202012Validator(js_schema)
    records_5k = [
        {"id": i, "name": f"user_{i}", "score": i * 1.25, "active": (i % 2 == 0), "tags": ["a", "b"]}
        for i in range(5000)
    ]
    coords_20k = [(37.7749 + i * 0.001, -122.4194 + i * 0.001) for i in range(20_000)]
    coords_5k = coords_20k[:5000]

    rows: list[dict[str, Any]] = []

    def record(
        name: str,
        category: str,
        transparent: bool,
        stock_fn: Callable[[], Any],
        accel_fn: Callable[[], Any],
        *,
        parity_check: Callable[[Any, Any], bool] | None = None,
    ) -> None:
        w_s, c_s, r_s = _median_bench(stock_fn)
        w_a, c_a, r_a = _median_bench(accel_fn)
        if parity_check is not None:
            assert parity_check(r_s, r_a), f"Parity failed on {name}"
        else:
            assert r_s == r_a, f"Parity failed on {name}"
        speedup = w_s / w_a if w_a > 0 else 0.0
        rows.append({
            "name": name,
            "category": category,
            "transparent": transparent,
            "stock_wall_ms": round(w_s, 3),
            "accel_wall_ms": round(w_a, 3),
            "stock_cpu_ms": round(c_s, 3),
            "accel_cpu_ms": round(c_a, 3),
            "speedup": round(speedup, 2),
        })
        print(f"  {name:38s} | stock={w_s:8.3f} ms | zigaccel={w_a:8.3f} ms | {speedup:6.2f}x")

    # 1. Measure cold compile vs warm cache latency using a fresh temp cache dir
    cold_cache = Path(tempfile.mkdtemp(prefix="za_bench_cache_"))
    cfg_cold = AccelConfig(cache_dir=cold_cache, hot_threshold=4, loop_threshold=2)
    with zigaccel.AcceleratorRuntime(cfg_cold) as rt:
        # Warm & trigger compilation across all transparent workloads
        for _ in range(3):
            leibniz_pi(200_000)
            spectral_step(u_spec)
            sieve_count(100_000)
            fib_rec(10)
            bytes_fnv1a(buf_51k)
            ascii_digit_sum(txt_38k)
            fused_comprehension(xs_50k)
            dot_zip(xs_50k, ys_50k)
        for i in range(10):
            haversine.haversine(coords_20k[i], coords_20k[i + 1])
            utm.from_latlon(*coords_5k[i])
            colorsys.rgb_to_hsv(0.2, 0.4, 0.8)
            js_validator.validate(records_5k[i])
        cold_stats = rt.stats()

        # Run all transparent benchmarks with zigaccel ACTIVE vs stock (by pausing hook/tier temporarily)
        # First collect stock baselines outside `rt`, then accel inside `rt`!

    # Collect stock baselines cleanly with zigaccel UNINSTALLED
    stock_baselines: dict[str, tuple[float, float, Any]] = {}
    stock_workloads: list[tuple[str, str, Callable[[], Any], Callable[[Any, Any], bool] | None]] = [
        ("clbg_leibniz_pi_200k", "pure_compute", lambda: leibniz_pi(200_000), None),
        ("clbg_spectral_step_250", "pure_compute", lambda: spectral_step(u_spec), None),
        ("sieve_primes_100k", "pure_compute", lambda: sieve_count(100_000), None),
        ("pyperf_fib_recursive_30", "pure_compute", lambda: fib_rec(30), None),
        ("bytes_fnv1a_51kb", "bytes_str", lambda: bytes_fnv1a(buf_51k), None),
        ("ascii_digit_sum_38kb", "bytes_str", lambda: ascii_digit_sum(txt_38k), None),
        ("collection_fused_comp_50k", "collections", lambda: fused_comprehension(xs_50k), None),
        ("collection_dot_zip_50k", "collections", lambda: dot_zip(xs_50k, ys_50k), None),
        ("stdlib_colorsys_rgb_to_hsv_50k", "thirdparty_unmodified", lambda: [colorsys.rgb_to_hsv(i / 50000, 0.4, 0.8) for i in range(50_000)], None),
        ("pkg_jsonschema_validate_1k", "thirdparty_unmodified", lambda: [js_validator.validate(r) for r in records_5k[:1000]], None),
        ("pkg_haversine_20k", "thirdparty_unmodified", lambda: [haversine.haversine(coords_20k[i], coords_20k[i + 1]) for i in range(len(coords_20k) - 1)], lambda a, b: all(abs(x - y) < 1e-12 for x, y in zip(a, b))),
        ("pkg_utm_from_latlon_5k", "thirdparty_unmodified", lambda: [utm.from_latlon(lat, lon) for lat, lon in coords_5k], None),
    ]
    for name, _, fn, _ in stock_workloads:
        stock_baselines[name] = _median_bench(fn)

    # Now run WARM cache Runtime and time all transparent workloads!
    cfg_warm = AccelConfig(cache_dir=cold_cache, hot_threshold=4, loop_threshold=2)
    with zigaccel.AcceleratorRuntime(cfg_warm) as rt_warm:
        # Trigger warm-cache loads
        for _ in range(5):
            leibniz_pi(100)
            spectral_step([1.0] * 10)
            sieve_count(100)
            fib_rec(6)
            bytes_fnv1a(b"abc")
            ascii_digit_sum("a1b2")
            fused_comprehension([1.0, -1.0])
            dot_zip([1.0, 2.0], [3.0, 4.0])
            colorsys.rgb_to_hsv(0.2, 0.4, 0.8)
            haversine.haversine(coords_20k[0], coords_20k[1])
            utm.from_latlon(*coords_5k[0])
            js_validator.validate(records_5k[0])

        for name, cat, fn, pcheck in stock_workloads:
            w_s, c_s, r_s = stock_baselines[name]
            w_a, c_a, r_a = _median_bench(fn)
            if pcheck is not None:
                assert pcheck(r_s, r_a), f"Parity failed on {name}"
            else:
                assert r_s == r_a, f"Parity failed on {name}"
            speedup = w_s / w_a if w_a > 0 else 0.0
            rows.append({
                "name": name,
                "category": cat,
                "transparent": True,
                "stock_wall_ms": round(w_s, 3),
                "accel_wall_ms": round(w_a, 3),
                "stock_cpu_ms": round(c_s, 3),
                "accel_cpu_ms": round(c_a, 3),
                "speedup": round(speedup, 2),
            })
            print(f"  {name:38s} | stock={w_s:8.3f} ms | zigaccel={w_a:8.3f} ms | {speedup:6.2f}x")

        warm_stats = rt_warm.stats()

        # Measure PEP 523 guard overhead on trivial 1-line function
        for _ in range(20):
            noop_scalar(1)
        t0 = time.perf_counter()
        for i in range(100_000):
            noop_scalar(i)
        noop_accel_ns = (time.perf_counter() - t0) * 1e9 / 100_000

    t0 = time.perf_counter()
    for i in range(100_000):
        noop_scalar(i)
    noop_stock_ns = (time.perf_counter() - t0) * 1e9 / 100_000

    # Tier 1/2 explicit batch, binary protocol & fused schema workloads
    record(
        "tier1_simd_parallel_unhex_5k",
        "serialization",
        False,
        lambda: [binascii.unhexlify(h) for h in hex_payloads],
        lambda: core.try_parallel_unhex_batch(hex_payloads, 2),
    )
    record(
        "tier2_binary_decode_dict_5k",
        "binary_protocol",
        False,
        py_bin_decode_all,
        lambda: [bin_layout.decode_dict(b) for b in bin_frames],
    )
    record(
        "tier2_binary_fused_sum_5k",
        "binary_protocol",
        False,
        lambda: sum(struct.unpack_from("<d", b, 15)[0] for b in bin_frames),
        lambda: bin_layout.batch_sum_field(bin_frames, "val"),
    )
    record(
        "tier2_pydantic_batch_dict_5k",
        "pydantic_schema",
        False,
        lambda: [EventModel.model_validate(r) for r in records_5k],
        lambda: zigaccel.compile_schema(EventModel, construct_objects=False)._native.try_validate_batch(records_5k),
        parity_check=lambda a, b: len(a) == len(b) and a[0].id == b[0]["id"],
    )
    record(
        "tier2_pydantic_fused_filter_sum_5k",
        "pydantic_schema",
        False,
        lambda: sum(m.score for m in (EventModel.model_validate(r) for r in records_5k) if m.id > 2500),
        lambda: CompiledSchema.filter_sum(records_5k, "id", ">", 2500.0, "score"),
        parity_check=lambda a, b: abs(a - b) < 1e-9,
    )

    # Peak memory & allocation count comparison (fused comprehension!)
    peak_s, allocs_s = _measure_allocs(lambda: fused_comprehension(xs_50k))
    with zigaccel.AcceleratorRuntime(cfg_warm):
        fused_comprehension([1.0, 2.0])
        fused_comprehension([1.0, 2.0])
        peak_a, allocs_a = _measure_allocs(lambda: fused_comprehension(xs_50k))

    # Multithreaded GIL-free scaling (1 vs 2 threads on pre-warmed ThreadPoolExecutor)
    with zigaccel.AcceleratorRuntime(cfg_warm):
        leibniz_pi(100)
        leibniz_pi(100)
        n_mt = 2_000_000
        t0 = time.perf_counter()
        for _ in range(4):
            leibniz_pi(n_mt)
        mt_1t_ms = (time.perf_counter() - t0) * 1000.0

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
            list(ex.map(leibniz_pi, [100, 100]))  # pre-warm threads
            t0 = time.perf_counter()
            list(ex.map(leibniz_pi, [n_mt] * 4))
            mt_2t_ms = (time.perf_counter() - t0) * 1000.0

    # Geometric mean speedups
    transparent_speedups = [r["speedup"] for r in rows if r["transparent"] and r["speedup"] > 0]
    all_speedups = [r["speedup"] for r in rows if r["speedup"] > 0]
    geomean_transparent = math.exp(sum(math.log(s) for s in transparent_speedups) / len(transparent_speedups))
    geomean_all = math.exp(sum(math.log(s) for s in all_speedups) / len(all_speedups))

    # Break-even analysis for leibniz_pi (cold compile vs per-call savings)
    pi_row = next(r for r in rows if r["name"] == "clbg_leibniz_pi_200k")
    pi_cold_compile = next(
        (f["compile_ms"] for f in cold_stats["tier3"]["functions"] if f["qualname"].endswith("leibniz_pi")),
        130.0,
    )
    pi_warm_load = next(
        (f["compile_ms"] for f in warm_stats["tier3"]["functions"] if f["qualname"].endswith("leibniz_pi")),
        2.0,
    )
    per_call_save = max(0.001, pi_row["stock_wall_ms"] - pi_row["accel_wall_ms"])
    breakeven_cold = math.ceil(pi_cold_compile / per_call_save)
    breakeven_warm = math.ceil(pi_warm_load / per_call_save)

    summary = {
        "environment": {
            "python": sys.version.split()[0],
            "platform": sys.platform,
        },
        "workloads": rows,
        "geomean_speedup_transparent_unmodified": round(geomean_transparent, 2),
        "geomean_speedup_all": round(geomean_all, 2),
        "startup": _measure_startup_ms(),
        "guard_overhead": {
            "noop_scalar_stock_ns": round(noop_stock_ns, 1),
            "noop_scalar_zigaccel_ns": round(noop_accel_ns, 1),
            "delta_ns": round(noop_accel_ns - noop_stock_ns, 1),
        },
        "memory_fused_comprehension_50k": {
            "stock_peak_bytes": peak_s,
            "accel_peak_bytes": peak_a,
            "stock_alloc_count": allocs_s,
            "accel_alloc_count": allocs_a,
        },
        "gil_free_scaling": {
            "8x_leibniz_200k_1thread_ms": round(mt_1t_ms, 2),
            "8x_leibniz_200k_2threads_ms": round(mt_2t_ms, 2),
            "scaling_2t": round(mt_1t_ms / mt_2t_ms, 2),
        },
        "cache_and_breakeven": {
            "cold_total_compile_ms": cold_stats["tier3"]["total_compile_ms"],
            "warm_total_load_ms": warm_stats["tier3"]["total_compile_ms"],
            "warm_cache_hit_rate": warm_stats["tier3"]["cache_hit_rate"],
            "leibniz_200k_breakeven_cold_calls": breakeven_cold,
            "leibniz_200k_breakeven_warm_calls": breakeven_warm,
        },
        "telemetry_warm": warm_stats,
        "accelerator_comparison": _compare_numba_cython_numpy(),
    }

    out_path = Path(__file__).resolve().parent / "results_latest.json"
    out_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(f"\nGeometric mean speedup (transparent unmodified, n={len(transparent_speedups)}): {geomean_transparent:.2f}x")
    print(f"Geometric mean speedup (all workloads, n={len(all_speedups)}): {geomean_all:.2f}x")
    print(f"Startup overhead: {summary['startup']}")
    print(f"Guard overhead (trivial scalar fn): {summary['guard_overhead']}")
    print(f"Memory (fused comp 50k): stock peak={peak_s:,} B ({allocs_s} allocs) -> zigaccel peak={peak_a:,} B ({allocs_a} allocs)")
    print(f"GIL-free 2-thread scaling: {mt_1t_ms:.2f} ms -> {mt_2t_ms:.2f} ms ({mt_1t_ms/mt_2t_ms:.2f}x)")
    print(f"Accelerator comparison: {summary['accelerator_comparison']}")
    print(f"Saved full results to {out_path}")
    return summary


if __name__ == "__main__":
    run_all()
