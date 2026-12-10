"""Paired fresh-process baseline for transparent CPython acceleration on Linux."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import random
import resource
import shutil
import statistics
import subprocess
import sys
import tempfile
import time

from workloads import WORKLOADS, setup


TIERS = {
    "disabled": (),
    "tier1": (1,),
    "tier2": (2,),
    "tier3": (3,),
    "compiler_free": (1, 2, 3),
    "cold_jit": (1, 2, 3),
    "warm_jit": (1, 2, 3),
    "artifact_cache": (1, 2, 3),
    "cold_toolchain": (1, 2, 3),
}
NO_COMPILER = {"disabled", "tier1", "tier2", "compiler_free", "artifact_cache"}
MODES = ("stock", *TIERS)
CALLS = 24


def rss_kib():
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss


def native_heap_probe():
    import ctypes

    class Mallinfo2(ctypes.Structure):
        _fields_ = [(name, ctypes.c_size_t) for name in (
            "arena", "ordblks", "smblks", "hblks", "hblkhd", "usmblks",
            "fsmblks", "uordblks", "fordblks", "keepcost",
        )]

    mallinfo2 = getattr(ctypes.CDLL(None), "mallinfo2", None)
    if mallinfo2 is None:
        return lambda: None
    mallinfo2.restype = Mallinfo2

    def heap_bytes():
        info = mallinfo2()
        return info.uordblks + info.hblkhd

    return heap_bytes


def worker(mode, workload, cache, instrument):
    import importlib.util

    cinderx_threshold = os.environ.get("EPONA_COMPETITIVE_CINDERX_THRESHOLD")
    if cinderx_threshold is not None:
        import cinderx
        from cinderx import jit

        cinderx.init()
        jit.enable()
        jit.compile_after_n_calls(int(cinderx_threshold))
        assert cinderx.is_initialized() and jit.is_enabled()

    if mode == "stock":
        assert importlib.util.find_spec("epona") is None, "Stock requires an Epona-free environment"
        epona = runtime = None
    else:
        import epona

        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        without_zig = mode in NO_COMPILER
        if without_zig:
            assert importlib.util.find_spec("ziglang") is None
            assert shutil.which("zig") is None
        tiers = TIERS[mode]
        runtime = epona.install(
            enable_tier1=1 in tiers, enable_tier2=2 in tiers, enable_tier3=3 in tiers,
            enable_zig_jit=not without_zig or mode == "artifact_cache", cache_dir=cache,
            hot_threshold=4, loop_threshold=2,
            measure_native_time=instrument, telemetry_level=2 if instrument else 1,
        )

    func, args = setup(workload)
    if mode == "warm_jit":
        for _ in range(CALLS):
            func(*args)

    if instrument:
        import tracemalloc

        heap_bytes = native_heap_probe()
        native_before = heap_bytes()
        tracemalloc.start()
        trace_before = tracemalloc.take_snapshot()
    hook_active = runtime is not None and 3 in TIERS[mode]
    hook_before = epona.hook.get_stats() if hook_active else {}
    code_before = (epona.hook.code_stats(func.__code__) or {}) if hook_active else {}
    start_child = resource.getrusage(resource.RUSAGE_CHILDREN)
    wall = time.perf_counter_ns()
    cpu = time.process_time_ns()
    first = func(*args)
    first_wall_ns = time.perf_counter_ns() - wall
    last = first
    for _ in range(CALLS - 1):
        last = func(*args)
    cpu_ns = time.process_time_ns() - cpu
    wall_ns = time.perf_counter_ns() - wall
    end_child = resource.getrusage(resource.RUSAGE_CHILDREN)
    peak_rss = rss_kib()

    hook_after = epona.hook.get_stats() if hook_active else {}
    code_after = (epona.hook.code_stats(func.__code__) or {}) if hook_active else {}
    if first != last:
        raise AssertionError(f"{mode}/{workload} produced inconsistent results")
    sample = {
        "wall_ns": wall_ns, "first_wall_ns": first_wall_ns, "cpu_ns": cpu_ns,
        "child_cpu_ns": round(1e9 * (
            end_child.ru_utime + end_child.ru_stime - start_child.ru_utime - start_child.ru_stime
        )),
        "peak_rss_kib": peak_rss, "child_peak_rss_kib": end_child.ru_maxrss,
        "result_sha256": hashlib.sha256(repr(last).encode()).hexdigest(),
        "hook": {key: hook_after[key] - hook_before[key] for key in (
            "eval_calls", "native_hits", "guard_fails", "compile_triggers",
            "type_mismatches", "repr_mismatches", "value_deopts", "dep_invalidations",
            "frame_ineligible", "exceptions", "sig_rejections",
        )} if hook_active else None,
        "target_code": {key: code_after.get(key, 0) - code_before.get(key, 0)
                         for key in ("hits", "guard_fails", "total_native_ns")},
    }
    if instrument:
        _, trace_peak = tracemalloc.get_traced_memory()
        trace_after = tracemalloc.take_snapshot()
        tracemalloc.stop()
        native_after = heap_bytes()
        stats = trace_after.compare_to(trace_before, "traceback")
        sample["allocations"] = {
            "python_traced_peak_bytes": trace_peak,
            "python_positive_live_block_difference": sum(max(0, row.count_diff) for row in stats),
            "glibc_in_use_bytes_before": native_before, "glibc_in_use_bytes_after": native_after,
        }
    if runtime is not None:
        stats = runtime.stats()
        sample["runtime"] = stats
        if mode == "artifact_cache" and workload == "range_sum":
            assert sample["target_code"]["hits"], sample
            assert stats["tier3"]["cache_hits"] or stats["tier3"]["kernel_matches"], sample
        if mode == "compiler_free" and workload == "sequence_sum":
            assert stats["tier3"]["kernel_matches"] and sample["target_code"]["hits"], sample
        if mode in {"tier3", "cold_jit", "warm_jit", "cold_toolchain"} and workload == "range_sum":
            assert sample["target_code"]["hits"], sample
        runtime.uninstall()
    if cinderx_threshold is not None:
        sample["cinderx"] = {
            "enabled": jit.is_enabled(),
            "target_compiled": jit.is_jit_compiled(func),
            "compile_after_n_calls": jit.get_compile_after_n_calls(),
        }
    print(json.dumps(sample))


def median_ratio(samples, reference):
    ratios = [base / trial for trial, base in zip(samples, reference, strict=True)]
    rng = random.Random(928)
    interval = sorted(statistics.median(rng.choices(ratios, k=len(ratios))) for _ in range(4_000))
    return {
        "median_paired_speedup": statistics.median(ratios),
        "bootstrap_95pct": [interval[100], interval[3899]],
    }


def run_probe(program, args):
    if shutil.which(program) is None:
        return {"available": False, "reason": f"{program} executable unavailable"}
    completed = subprocess.run([program, *args], capture_output=True, text=True)
    return {"available": completed.returncode == 0,
            "stderr": completed.stderr.strip(), "stdout": completed.stdout.strip()}


def run(args):
    os.sched_setaffinity(0, {args.cpu})
    script = str(Path(__file__).resolve())
    rng = random.Random(args.seed)
    with tempfile.TemporaryDirectory(prefix="epona-competitive-") as tmp:
        scratch = Path(tmp)
        no_compiler_path = scratch / "empty-bin"
        no_compiler_path.mkdir()

        def launch(mode, workload, cache, instrument=False):
            if mode == "stock":
                executable = args.stock_python
            elif mode in NO_COMPILER:
                executable = args.wheel_python
            else:
                executable = args.jit_python
            env = dict(os.environ, PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1",
                       OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
            for key in ("PYTHONPATH", "EPONA_CACHE_DIR", "ZIG_LIB_DIR", "ZIG"):
                env.pop(key, None)
            env["ZIG_GLOBAL_CACHE_DIR"] = str(
                cache / "zig-global-cache" if mode == "cold_toolchain" else scratch / "zig-toolchain"
            )
            if mode in NO_COMPILER:
                env["PATH"] = str(no_compiler_path)
            command = [str(executable), script, "--worker", mode, workload, str(cache), str(int(instrument))]
            start = time.perf_counter_ns()
            result = subprocess.run(command, env=env, capture_output=True, text=True)
            elapsed = time.perf_counter_ns() - start
            if result.returncode:
                raise RuntimeError(f"{mode}/{workload} failed ({result.returncode})\n{result.stderr}")
            sample = json.loads(result.stdout)
            sample["process_wall_ns"] = elapsed
            return sample

        samples = {}
        instrumented = {}
        priming = {}
        for workload in args.workload:
            print(f"Measuring {workload}", file=sys.stderr, flush=True)
            cache = scratch / f"artifact-{workload}"
            prime = launch("cold_jit", workload, cache)
            priming[workload] = prime
            modes = [mode for mode in MODES if mode != "cold_toolchain" or workload == "range_sum"]
            samples[workload] = {mode: [] for mode in modes}
            for repeat in range(args.samples):
                rng.shuffle(modes)
                for position, mode in enumerate(modes):
                    cache_dir = cache if mode == "artifact_cache" else scratch / f"{workload}-{repeat}-{mode}"
                    sample = launch(mode, workload, cache_dir)
                    sample.update(repeat=repeat, position=position)
                    samples[workload][mode].append(sample)
            if not args.no_probes:
                rng.shuffle(modes)
                instrumented[workload] = {
                    mode: launch(mode, workload,
                                 cache if mode == "artifact_cache" else scratch / f"probe-{workload}-{mode}",
                                 instrument=True)
                    for mode in modes if mode != "cold_toolchain"
                }

    summary = {}
    for workload, modes in samples.items():
        checksums = {sample["result_sha256"] for runs in modes.values() for sample in runs}
        checksums.update(sample["result_sha256"] for sample in instrumented.get(workload, {}).values())
        checksums.add(priming[workload]["result_sha256"])
        if len(checksums) != 1:
            raise AssertionError(f"CPython result mismatch on {workload}")
        summary[workload] = {}
        for mode, runs in modes.items():
            summary[workload][mode] = {
                metric: {"median": statistics.median(row[metric] for row in runs),
                         **median_ratio([row[metric] for row in runs], [row[metric] for row in modes["stock"]])}
                for metric in ("wall_ns", "first_wall_ns", "process_wall_ns")
            }

    report = {
        "format": 1, "category": "A", "revision": args.revision,
        "python": platform.python_version(), "platform": platform.platform(),
        "cpu_affinity": sorted(os.sched_getaffinity(0)), "seed": args.seed,
        "cpu_model": next((line.partition(":")[2].strip() for line in
                          Path("/proc/cpuinfo").read_text().splitlines() if line.startswith("model name")), None),
        "cpu_quota": Path("/sys/fs/cgroup/cpu.max").read_text().strip()
        if Path("/sys/fs/cgroup/cpu.max").is_file() else None,
        "kernel_perf_event_paranoid": Path("/proc/sys/kernel/perf_event_paranoid").read_text().strip(),
        "hardware_counter_probe": run_probe("perf", [
            "stat", "-e", "instructions,cycles,cache-misses,branch-misses", "--", "true",
        ]),
        "native_allocation_count": {"available": False, "reason": "No allocation-event profiler configured"},
        "calls_per_process": CALLS, "summary": summary, "samples": samples,
        "artifact_priming": priming, "instrumented": instrumented,
    }
    args.output.write_text(json.dumps(report, indent=2) + "\n")


def main():
    if sys.argv[1:2] == ["--worker"]:
        _, _, mode, workload, cache, instrument = sys.argv
        worker(mode, workload, cache, instrument == "1")
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("stock", "wheel", "jit"):
        parser.add_argument(f"--{name}-python", required=True, type=Path)
    parser.add_argument("--workload", action="append", choices=WORKLOADS)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--seed", type=int, default=582370)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--no-probes", action="store_true")
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    args.workload = args.workload or WORKLOADS
    run(args)


if __name__ == "__main__":
    main()
