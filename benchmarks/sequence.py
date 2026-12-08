"""Measure early-exit and full-scan sequence workloads against stock CPython.

Separates compilation and data construction from steady-state execution, randomizes
measurement order across stock vs zigaccel, verifies native execution hits, and
reports raw samples + dispersion (min, median, IQR, p95).
"""

from __future__ import annotations

import json
import random
import statistics
import tempfile
import time
from pathlib import Path

import zigaccel


def first_negative(xs):
    for x in xs:
        if x < 0:
            return x
    return 0


def sum_loop_i64(xs):
    total = 0
    for x in xs:
        total += x
    return total


def _summarize(samples: list[float]) -> dict[str, float]:
    s = sorted(samples)
    n = len(s)
    q1 = s[n // 4]
    q3 = s[(3 * n) // 4]
    p95 = s[min(n - 1, int(0.95 * (n - 1)))]
    return {
        "min": round(s[0], 2),
        "median": round(statistics.median(s), 2),
        "iqr": round(q3 - q1, 2),
        "p95": round(p95, 2),
    }


def _bench_ns(fn, arg, iters: int, rounds: int = 11) -> list[float]:
    samples: list[float] = []
    for _ in range(rounds):
        t0 = time.perf_counter_ns()
        for _ in range(iters):
            fn(arg)
        samples.append((time.perf_counter_ns() - t0) / iters)
    return samples


def main() -> None:
    n = 100_000
    cases = {
        "early_exit_first": (first_negative, [-1] + [2] * (n - 1), -1, 200),
        "early_exit_middle": (first_negative, [2] * (n // 2) + [-1] + [2] * (n // 2 - 1), -1, 10),
        "early_exit_last": (first_negative, [2] * (n - 1) + [-1], -1, 10),
        "early_exit_absent": (first_negative, [2] * n, 0, 10),
        "dense_full_scan_sum": (sum_loop_i64, [2] * n, 2 * n, 10),
    }

    order = list(cases.keys())
    random.Random(73).shuffle(order)

    stock_samples: dict[str, list[float]] = {}
    for name in order:
        fn, xs, expected, iters = cases[name]
        assert fn(xs) == expected
        stock_samples[name] = _bench_ns(fn, xs, iters)

    active_samples: dict[str, list[float]] = {}
    native_hits: dict[str, int] = {}
    with tempfile.TemporaryDirectory() as directory:
        with zigaccel.install(cache_dir=Path(directory), loop_threshold=1):
            # Warm & compile both functions once before steady-state timing
            assert first_negative([-1, 2]) == -1
            assert sum_loop_i64([1, 2, 3]) == 6
            assert zigaccel.hook.code_stats(first_negative.__code__)["hits"] > 0
            assert zigaccel.hook.code_stats(sum_loop_i64.__code__)["hits"] > 0

            random.Random(74).shuffle(order)
            for name in order:
                fn, xs, expected, iters = cases[name]
                h0 = zigaccel.hook.code_stats(fn.__code__)["hits"]
                assert fn(xs) == expected
                active_samples[name] = _bench_ns(fn, xs, iters)
                h1 = zigaccel.hook.code_stats(fn.__code__)["hits"]
                native_hits[name] = h1 - h0
                assert native_hits[name] >= iters * 11, f"Missing native hits on {name}: {native_hits[name]}"

    report = {}
    for name in cases:
        s_sum = _summarize(stock_samples[name])
        a_sum = _summarize(active_samples[name])
        report[name] = {
            "stock_ns": stock_samples[name],
            "active_ns": active_samples[name],
            "stock_summary_ns": s_sum,
            "active_summary_ns": a_sum,
            "median_speedup": round(s_sum["median"] / a_sum["median"], 3) if a_sum["median"] > 0 else 0.0,
            "native_hits": native_hits[name],
        }

    # Preserve top-level ns_per_call / native_hits keys for backward compatibility with existing scripts
    output = {
        "length": n,
        "ns_per_call": active_samples["early_exit_first"],
        "native_hits": native_hits["early_exit_first"],
        "scenarios": report,
    }
    print(json.dumps(output, indent=2))


if __name__ == "__main__":
    main()
