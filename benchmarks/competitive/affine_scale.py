"""Warm affine reductions, paired by fresh process and input."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

from baseline import median_ratio
from workloads import range_affine, range_floor


CASES = {
    **{f"scale-{n}": (0, n, 1, 7, -19, 42) for n in (0, 1, 16, 256, 4096, 65_536, 262_144)},
    "negative-stride": (254_672, -189_003, -13, -19, 221, -121),
    "wide-cancelling": (-301, 302, 1, (1 << 63) - 1, 0, 11),
    "wide-output": (-(1 << 63), -(1 << 63) + 513, 5, (1 << 63) - 1, -90, 1),
    "bigint-fallback": (1 << 1000, (1 << 1000) + 2048, 3, 1 << 1000, -53, 3),
}
FLOOR_CASES = {
    **{f"scale-{n}": (0, n, 1, 832_040, -237, 1_346_269, 21)
       for n in (0, 1, 16, 256, 4096, 65_536, 262_144)},
    "negative-stride-and-divisor": (254_672, -189_003, -13, -93_966, 221, -121_393, -121),
    "wide-modulus": (2, 2050, 1, (1 << 31) - 1, 7, 1 << 32, -7),
    "wide-coefficient": (5, 1029, 1, (1 << 63) - 1, 0, 3, 11),
    "bigint-fallback": (1 << 1000, (1 << 1000) + 2048, 3, 1 << 1000, -53, 73, 3),
}
FLOOR_FALLBACKS = {"scale-0", "bigint-fallback"}


def closed_form(start, stop, step, scale, bias, seed):
    count = len(range(start, stop, step))
    if count == 0:
        return seed
    last = start + (count - 1) * step
    return seed + scale * (count * (start + last) // 2) + count * bias


def euclidean_formula(start, stop, step, scale, bias, divisor, seed):
    count = len(range(start, stop, step))
    if count == 0:
        return seed
    sign = -1 if divisor < 0 else 1
    modulus = abs(divisor)
    slope = sign * scale * step
    intercept = sign * (scale * start + bias)
    total = seed
    while True:
        q_a, slope = divmod(slope, modulus)
        q_b, intercept = divmod(intercept, modulus)
        total += q_a * (count * (count - 1) // 2) + q_b * count
        count, intercept = divmod(slope * count + intercept, modulus)
        if count == 0:
            return total
        slope, modulus = modulus, slope


def worker(mode, case, cache, family):
    runtime = None
    is_floor = family == "floor"
    func = range_floor if is_floor else range_affine
    cases = FLOOR_CASES if is_floor else CASES
    if mode in ("baseline-jit", "epona-wheel"):
        import epona

        warm = (0, 9, 1, 1, 0, 2, 0) if is_floor else (1, 9, 1, 1, 0, 0)
        oracle = func(*warm)
        has_zig = mode == "baseline-jit"
        runtime = epona.install(enable_tier1=False, enable_tier2=False, loop_threshold=1,
                                enable_zig_jit=has_zig, cache_dir=cache)
        assert func(*warm) == oracle
    elif mode == "python-formula":
        func = euclidean_formula if is_floor else closed_form

    args = cases[case]
    checksum = hashlib.sha256(repr(func(*args)).encode()).hexdigest()
    repeats = 1
    while True:
        start = time.perf_counter_ns()
        for _ in range(repeats):
            func(*args)
        elapsed = time.perf_counter_ns() - start
        if elapsed >= 8_000_000 or repeats >= 16_384:
            break
        repeats *= 2

    before = (epona.hook.code_stats(func.__code__) or {}) if runtime else {}
    start = time.perf_counter_ns()
    for _ in range(repeats):
        result = func(*args)
    elapsed = time.perf_counter_ns() - start
    after = (epona.hook.code_stats(func.__code__) or {}) if runtime else {}
    hits = after.get("hits", 0) - before.get("hits", 0)
    guard_fails = after.get("guard_fails", 0) - before.get("guard_fails", 0)
    if mode == "epona-wheel":
        fallbacks = FLOOR_FALLBACKS if is_floor else {"scale-0", "bigint-fallback"}
        expected = 0 if case in fallbacks else repeats
        assert hits == expected, (case, hits, repeats)
    if runtime:
        runtime.uninstall()
    assert hashlib.sha256(repr(result).encode()).hexdigest() == checksum
    print(json.dumps({"wall_ns_per_call": elapsed / repeats, "calls": repeats,
                      "native_hits": hits, "guard_fails": guard_fails, "checksum": checksum}))


def main():
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    for variant in ("stock", "baseline", "candidate"):
        parser.add_argument(f"--{variant}-python", required=True, type=Path)
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--family", choices=("affine", "floor"), default="affine")
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    os.sched_setaffinity(0, {args.cpu})
    modes = {
        "stock": args.stock_python, "baseline-jit": args.baseline_python,
        "epona-wheel": args.candidate_python, "python-formula": args.stock_python,
    }
    cases = FLOOR_CASES if args.family == "floor" else CASES
    data = {case: {mode: [] for mode in modes} for case in cases}
    jobs = [(case, mode) for case in cases for mode in modes]
    rng = random.Random(205079)
    with tempfile.TemporaryDirectory(prefix="epona-affine-") as tmp:
        env = dict(os.environ, PYTHONHASHSEED="0", ZIG_GLOBAL_CACHE_DIR=str(Path(tmp) / "zig"))
        for key in ("PYTHONPATH", "EPONA_CACHE_DIR", "ZIG_LIB_DIR", "ZIG"):
            env.pop(key, None)
        for pair in range(args.samples):
            rng.shuffle(jobs)
            for position, (case, mode) in enumerate(jobs):
                command = [str(modes[mode]), str(Path(__file__).resolve()), "--worker",
                           mode, case, str(Path(tmp) / "artifacts"), args.family]
                worker_env = dict(env, PATH="") if mode == "epona-wheel" else env
                result = subprocess.run(command, env=worker_env, capture_output=True, text=True)
                if result.returncode:
                    raise RuntimeError(f"{case}/{mode} failed\n{result.stderr}")
                sample = json.loads(result.stdout)
                data[case][mode].append(dict(sample, pair=pair, position=position))

    summaries = {}
    for case, measurements in data.items():
        assert len({sample["checksum"] for runs in measurements.values() for sample in runs}) == 1
        times = {mode: [sample["wall_ns_per_call"] for sample in runs]
                 for mode, runs in measurements.items()}
        summaries[case] = {
            mode: {"median_ns": statistics.median(values), **median_ratio(values, times["stock"])}
            for mode, values in times.items()
        }
        summaries[case]["epona_vs_manual_formula"] = median_ratio(times["epona-wheel"], times["python-formula"])
    args.output.write_text(json.dumps({
        "format": 1, "cpu": args.cpu, "inputs": cases, "family": args.family,
        "categories": {"stock": "A", "baseline-jit": "A", "epona-wheel": "A", "python-formula": "B"},
        "summary": summaries, "raw": data,
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
