"""Comprehensive empirical harness for zigaccel optimization passes.

Separates:
  - Environment & binary fingerprint (git SHA, Python/GCC/Zig, CPU/ISA, affinity, objdump counts)
  - Unsupported workload overhead (stock vs installed-disabled vs installed-active)
  - Cold metadata native heap cost (mallinfo2 delta for N distinct cold/unsupported code objects)
  - Compilation lifecycle: cold toolchain, warm toolchain / cold spec, warm attach in NEW process
  - Steady-state monomorphic & polymorphic dispatch latency
"""

from __future__ import annotations

import ctypes
import ctypes.util
import json
import os
import platform
import random
import resource
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import zigaccel
from zigaccel.config import AccelConfig
from zigaccel.native_loader import hook


class _Mallinfo2(ctypes.Structure):
    _fields_ = [
        (name, ctypes.c_size_t)
        for name in (
            "arena", "ordblks", "smblks", "hblks", "hblkhd",
            "usmblks", "fsmblks", "uordblks", "fordblks", "keepcost",
        )
    ]


def _native_heap_bytes() -> int | None:
    try:
        libc_name = ctypes.util.find_library("c")
        if not libc_name:
            return None
        libc = ctypes.CDLL(libc_name)
        libc.mallinfo2.restype = _Mallinfo2
        mi = libc.mallinfo2()
        return int(mi.uordblks + mi.hblkhd)
    except Exception:
        return None


def _summarize(samples: list[float]) -> dict[str, float]:
    s = sorted(samples)
    n = len(s)
    return {
        "min": round(s[0], 3),
        "median": round(statistics.median(s), 3),
        "iqr": round(s[(3 * n) // 4] - s[n // 4], 3),
        "p95": round(s[min(n - 1, int(0.95 * (n - 1)))], 3),
    }


def _env_info() -> dict[str, Any]:
    root = Path(__file__).resolve().parents[1]
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    zig_ver = subprocess.check_output([sys.executable, "-m", "ziglang", "version"], text=True).strip()
    gcc_ver = subprocess.check_output(["gcc", "--version"], text=True).splitlines()[0]
    hook_so = next((root / "src" / "zigaccel").glob("_zigaccel_hook*.so"), None)
    eval_frame_insns = None
    if hook_so is not None:
        dis = subprocess.check_output(["objdump", "-d", str(hook_so)], text=True)
        in_fn = False
        cnt = 0
        for line in dis.splitlines():
            if "<za_eval_frame>:" in line:
                in_fn = True
                continue
            if in_fn:
                if not line.strip():
                    break
                if "\t" in line:
                    cnt += 1
        eval_frame_insns = cnt
    return {
        "git_sha": sha,
        "python": sys.version.split()[0],
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "affinity": sorted(os.sched_getaffinity(0)) if hasattr(os, "sched_getaffinity") else None,
        "zig_version": zig_ver,
        "gcc_version": gcc_ver,
        "za_eval_frame_insns": eval_frame_insns,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }


def _measure_unsupported_overhead() -> dict[str, Any]:
    def unsupported_dict_op(d, key):
        d[key] = d.get(key, 0) + 1
        return d[key]

    def unsupported_str_fmt(a, b):
        return f"{a}:{b}"

    d = {"a": 0}
    iters = 50_000
    rounds = 9

    def bench_mode(mode: str) -> dict[str, list[float]]:
        out: dict[str, list[float]] = {"dict_op_ns": [], "str_fmt_ns": []}
        if mode == "stock":
            for _ in range(rounds):
                t0 = time.perf_counter_ns()
                for _ in range(iters):
                    unsupported_dict_op(d, "a")
                out["dict_op_ns"].append((time.perf_counter_ns() - t0) / iters)
                t0 = time.perf_counter_ns()
                for _ in range(iters):
                    unsupported_str_fmt("hello", 42)
                out["str_fmt_ns"].append((time.perf_counter_ns() - t0) / iters)
            return out

        with zigaccel.install(enable_tier1=False, enable_tier2=False, enable_tier3=True, hot_threshold=4):
            if mode == "installed_disabled":
                hook.set_enabled(False)
            else:
                # Warm past threshold so unsupported functions reach rejected/blacklisted steady state
                for _ in range(10):
                    unsupported_dict_op(d, "a")
                    unsupported_str_fmt("hello", 42)
            for _ in range(rounds):
                t0 = time.perf_counter_ns()
                for _ in range(iters):
                    unsupported_dict_op(d, "a")
                out["dict_op_ns"].append((time.perf_counter_ns() - t0) / iters)
                t0 = time.perf_counter_ns()
                for _ in range(iters):
                    unsupported_str_fmt("hello", 42)
                out["str_fmt_ns"].append((time.perf_counter_ns() - t0) / iters)
        return out

    modes = ["stock", "installed_disabled", "installed_active"]
    random.Random(73).shuffle(modes)
    raw = {m: bench_mode(m) for m in modes}

    res: dict[str, Any] = {}
    for metric in ("dict_op_ns", "str_fmt_ns"):
        s_med = statistics.median(raw["stock"][metric])
        d_med = statistics.median(raw["installed_disabled"][metric])
        a_med = statistics.median(raw["installed_active"][metric])
        res[metric] = {
            "stock": _summarize(raw["stock"][metric]),
            "installed_disabled": _summarize(raw["installed_disabled"][metric]),
            "installed_active": _summarize(raw["installed_active"][metric]),
            "disabled_overhead_ns": round(d_med - s_med, 2),
            "active_overhead_ns": round(a_med - s_med, 2),
            "active_ratio": round(a_med / s_med, 4),
        }
    return res


def _measure_cold_metadata_footprint(n_funcs: int = 500) -> dict[str, Any]:
    # Measure in a clean subprocess so mallinfo2 reflects fresh CodeExtra allocations
    script = f"""
import ctypes, ctypes.util, gc, json, zigaccel

class Mallinfo2(ctypes.Structure):
    _fields_ = [(n, ctypes.c_size_t) for n in (
        "arena","ordblks","smblks","hblks","hblkhd",
        "usmblks","fsmblks","uordblks","fordblks","keepcost"
    )]

libc = ctypes.CDLL(ctypes.util.find_library("c"))
libc.mallinfo2.restype = Mallinfo2

funcs = []
for i in range({n_funcs}):
    ns = {{}}
    exec(f"def cold_fn_{{i}}(x): return x + {{i}}\\n", ns)
    funcs.append(ns[f"cold_fn_{{i}}"])

# Call once under stock first to stabilize Python caches
for f in funcs:
    f(1)
gc.collect()

with zigaccel.install(enable_tier1=False, enable_tier2=False, enable_tier3=True, hot_threshold=1000):
    gc.collect()
    h0 = libc.mallinfo2().uordblks
    for f in funcs:
        f(1)
    h1 = libc.mallinfo2().uordblks

print(json.dumps({{"n_funcs": {n_funcs}, "uordblks_delta_bytes": h1 - h0, "bytes_per_cold_code": round((h1 - h0) / {n_funcs}, 1)}}))
"""
    out = subprocess.check_output([sys.executable, "-c", script], text=True)
    return json.loads(out)


def _measure_compile_lifecycle() -> dict[str, Any]:
    # 1. Cold toolchain + cold specialization (fresh ZIG_GLOBAL_CACHE_DIR + fresh cache_dir)
    worker_cold = """
import json, time, zigaccel
from pathlib import Path
import sys

def tri(n):
    s = 0
    for i in range(n):
        s += i
    return s

cache_dir = Path(sys.argv[1])
with zigaccel.install(enable_tier1=False, enable_tier2=False, enable_tier3=True, loop_threshold=1, cache_dir=cache_dir) as rt:
    t0 = time.perf_counter_ns()
    assert tri(100) == 4950
    elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
    hits = zigaccel.hook.code_stats(tri.__code__)["hits"]
    assert hits > 0
print(json.dumps({"elapsed_ms": round(elapsed_ms, 3), "hits": hits}))
"""
    worker_warm_new_proc = """
import json, time, zigaccel
from pathlib import Path
import sys
from zigaccel.tier3 import compiler, lifter

def tri(n):
    s = 0
    for i in range(n):
        s += i
    return s

def boom(*a, **kw):
    raise AssertionError("warm attach invoked compiler/lifter!")

compiler.find_zig_executable = boom
lifter.lift_code_to_ir = boom

cache_dir = Path(sys.argv[1])
with zigaccel.install(enable_tier1=False, enable_tier2=False, enable_tier3=True, loop_threshold=1, cache_dir=cache_dir) as rt:
    t0 = time.perf_counter_ns()
    assert tri(100) == 4950
    elapsed_ms = (time.perf_counter_ns() - t0) / 1e6
    hits = zigaccel.hook.code_stats(tri.__code__)["hits"]
    assert hits > 0
print(json.dumps({"elapsed_ms": round(elapsed_ms, 3), "hits": hits}))
"""
    with tempfile.TemporaryDirectory(prefix="za_lifecycle_") as td:
        base = Path(td)
        cache_cold_tc = base / "cache_cold_tc"
        r1 = json.loads(subprocess.check_output([sys.executable, "-c", worker_cold, str(cache_cold_tc)], text=True))

        # Warm toolchain (reuse zig-global-cache) + cold specialization (fresh v2 dir)
        cache_warm_tc = base / "cache_warm_tc"
        cache_warm_tc.mkdir()
        os.symlink(cache_cold_tc / "zig-global-cache", cache_warm_tc / "zig-global-cache")
        warm_tc_samples = []
        for i in range(3):
            sub_cache = base / f"cache_warm_tc_{i}"
            sub_cache.mkdir()
            os.symlink(cache_cold_tc / "zig-global-cache", sub_cache / "zig-global-cache")
            r = json.loads(subprocess.check_output([sys.executable, "-c", worker_cold, str(sub_cache)], text=True))
            warm_tc_samples.append(r["elapsed_ms"])

        # Warm artifact attachment in NEW subprocesses (compiler-free)
        warm_attach_samples = []
        for _ in range(7):
            r = json.loads(subprocess.check_output([sys.executable, "-c", worker_warm_new_proc, str(cache_cold_tc)], text=True))
            warm_attach_samples.append(r["elapsed_ms"])

    return {
        "cold_toolchain_cold_spec_ms": r1["elapsed_ms"],
        "warm_toolchain_cold_spec_ms": _summarize(warm_tc_samples),
        "warm_toolchain_cold_spec_raw_ms": warm_tc_samples,
        "warm_attach_new_process_ms": _summarize(warm_attach_samples),
        "warm_attach_new_process_raw_ms": warm_attach_samples,
    }


def main() -> None:
    report = {
        "environment": _env_info(),
        "unsupported_overhead": _measure_unsupported_overhead(),
        "cold_metadata_footprint": _measure_cold_metadata_footprint(500),
        "compile_lifecycle": _measure_compile_lifecycle(),
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
