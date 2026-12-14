"""Phase 6 & 10 supplementary benchmarks:
1. Honest incremental computation study:
   - Immutable tuple repeated queries (`ImmutableMomentCache`, O(1) after first pass)
   - Explicit `VersionedIntSeries` O(1) delta propagation on 1-element mutations
   - Honest `MutableListDeltaTracker` O(n) change-detection scan cost (negative result!)
2. Separated manual-rewrite NumPy comparison (explicitly distinguished from
   transparent unmodified-Python acceleration).
"""

from __future__ import annotations

import json
import pathlib
import random
import statistics
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))

import numpy as np
import epona
from epona.tier3.semantic.incremental import (
    ImmutableMomentCache,
    MutableListDeltaTracker,
    VersionedIntSeries,
)


def _bps_adjust(p: int) -> int:
    return (p - 1000) * 3


def _fin_risk(prices):
    return sum(_bps_adjust(p) ** 2 for p in prices)


def bench_incremental() -> dict:
    rng = random.Random(606)
    n = 10_000
    base_list = [rng.randint(500, 2500) for _ in range(n)]
    base_tuple = tuple(base_list)
    proj = (9_000_000, -18_000, 0, 9, 0, 0)  # ((x - 1000) * 3)**2

    # 1. Repeated queries over immutable tuple (20 queries)
    def run_stock_tuple():
        s = 0
        for _ in range(20):
            s ^= _fin_risk(base_tuple)
        return s

    t_stock_tup = statistics.median([_time_ms(run_stock_tuple) for _ in range(5)])

    with epona.install(enable_zig_jit=False, enable_incremental=False, hot_threshold=2, loop_threshold=2):
        run_stock_tuple()
        t_ep_noinc_tup = statistics.median([_time_ms(run_stock_tuple) for _ in range(5)])

    with epona.install(enable_zig_jit=False, enable_incremental=True, hot_threshold=2, loop_threshold=2):
        run_stock_tuple()
        t_ep_inc_tup = statistics.median([_time_ms(run_stock_tuple) for _ in range(5)])

    # 2. 50 single-element mutations + re-query (n = 10,000)
    mut_ops = [(rng.randrange(n), rng.randint(500, 2500)) for _ in range(50)]

    def run_stock_mut():
        arr = list(base_list)
        acc = 0
        for idx, val in mut_ops:
            arr[idx] = val
            acc ^= _fin_risk(arr)
        return acc

    def run_epona_full_mut():
        arr = list(base_list)
        acc = 0
        for idx, val in mut_ops:
            arr[idx] = val
            acc ^= _fin_risk(arr)
        return acc

    def run_versioned_delta():
        vs = VersionedIntSeries(base_list)
        acc = 0
        for idx, val in mut_ops:
            vs.set_item(idx, val)
            acc ^= vs.eval_poly(proj)
        return acc

    def run_mutable_scan_tracker():
        arr = list(base_list)
        tracker = MutableListDeltaTracker()
        tracker.query_poly(arr, proj)
        acc = 0
        for idx, val in mut_ops:
            arr[idx] = val
            acc ^= tracker.query_poly(arr, proj)
        return acc

    ref_mut = run_stock_mut()
    assert run_versioned_delta() == ref_mut
    assert run_mutable_scan_tracker() == ref_mut

    t_stock_mut = statistics.median([_time_ms(run_stock_mut) for _ in range(3)])
    with epona.install(enable_zig_jit=False, enable_incremental=False, hot_threshold=2, loop_threshold=2):
        run_epona_full_mut()
        t_ep_full_mut = statistics.median([_time_ms(run_epona_full_mut) for _ in range(3)])
    t_ver_delta = statistics.median([_time_ms(run_versioned_delta) for _ in range(5)])
    t_mut_scan = statistics.median([_time_ms(run_mutable_scan_tracker) for _ in range(3)])

    return {
        "n": n,
        "immutable_tuple_20_queries_ms": {
            "stock": round(t_stock_tup, 4),
            "epona_no_incremental": round(t_ep_noinc_tup, 4),
            "epona_incremental": round(t_ep_inc_tup, 4),
            "speedup_inc_vs_stock": round(t_stock_tup / t_ep_inc_tup, 2),
            "speedup_inc_vs_noinc": round(t_ep_noinc_tup / t_ep_inc_tup, 2),
        },
        "single_elem_50_mutations_ms": {
            "stock_full_recompute": round(t_stock_mut, 4),
            "epona_native_full_recompute": round(t_ep_full_mut, 4),
            "versioned_int_series_o1_delta": round(t_ver_delta, 4),
            "mutable_list_scan_tracker": round(t_mut_scan, 4),
            "speedup_versioned_vs_stock": round(t_stock_mut / t_ver_delta, 2),
            "speedup_versioned_vs_epona_full": round(t_ep_full_mut / t_ver_delta, 2),
            "mutable_scan_vs_epona_full": round(t_ep_full_mut / t_mut_scan, 3),
        },
    }


def bench_manual_numpy_comparison() -> dict:
    """Manually rewritten NumPy equivalents (NOT transparent Python) on numeric workloads."""
    rng = random.Random(101)
    prices = [rng.randint(500, 2500) for _ in range(12_000)]
    prices_np = np.array(prices, dtype=np.int64)

    rng7 = random.Random(107)
    pts = [rng7.randint(-1000, 1000) for _ in range(1000)]
    qs = [rng7.randint(-1000, 1000) for _ in range(250)]
    pts_np = np.array(pts, dtype=np.int64)
    qs_np = np.array(qs, dtype=np.int64)

    rng10 = random.Random(110)
    pa = [rng10.randint(-50, 50) for _ in range(256)]
    pb = [rng10.randint(-50, 50) for _ in range(256)]
    pa_np = np.array(pa, dtype=np.int64)
    pb_np = np.array(pb, dtype=np.int64)

    rng16 = random.Random(116)
    gas = [rng16.randint(21_000, 150_000) for _ in range(12_000)]
    gas_np = np.array(gas, dtype=np.int64)

    # Compare both pre-converted ndarray AND list->ndarray conversion cost
    out = {}
    cases = [
        ("fin_risk_variance", lambda: int(np.sum(((prices_np - 1000) * 3) ** 2)),
         lambda: int(np.sum(((np.asarray(prices, dtype=np.int64) - 1000) * 3) ** 2))),
        ("sci_pairwise_potential", lambda: np.sum((pts_np[None, :] - qs_np[:, None]) ** 2, axis=1).tolist(),
         lambda: np.sum((np.asarray(pts, dtype=np.int64)[None, :] - np.asarray(qs, dtype=np.int64)[:, None]) ** 2, axis=1).tolist()),
        ("sym_poly_mul", lambda: np.convolve(pa_np, pb_np).tolist(),
         lambda: np.convolve(np.asarray(pa, dtype=np.int64), np.asarray(pb, dtype=np.int64)).tolist()),
        ("chain_gas_prefix", lambda: np.cumsum(gas_np * 2).tolist(),
         lambda: np.cumsum(np.asarray(gas, dtype=np.int64) * 2).tolist()),
    ]
    for name, fn_pre, fn_conv in cases:
        fn_pre(); fn_conv()
        t_pre = statistics.median([_time_ms(fn_pre) for _ in range(7)])
        t_conv = statistics.median([_time_ms(fn_conv) for _ in range(7)])
        out[name] = {
            "numpy_preconverted_ms": round(t_pre, 4),
            "numpy_with_list_conversion_ms": round(t_conv, 4),
        }
    return out


def _time_ms(fn) -> float:
    t0 = time.perf_counter()
    fn()
    return (time.perf_counter() - t0) * 1000.0


def main() -> None:
    res = {
        "incremental": bench_incremental(),
        "manual_numpy_rewrites": bench_manual_numpy_comparison(),
    }
    out_path = pathlib.Path(__file__).with_name("incremental_and_native.json")
    out_path.write_text(json.dumps(res, indent=2) + "\n")
    print(json.dumps(res, indent=2))


if __name__ == "__main__":
    main()
