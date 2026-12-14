"""Phase 9: Profile stock CPython on the independent 22-workload portfolio BEFORE optimization.

Measures wall-clock execution time, `cProfile` exclusive CPU time per function,
call counts, and ranks missed optimization opportunities across all 12 domains.
Writes raw JSON to `benchmarks/competitive/semantic/stock_profile.json`.
"""

from __future__ import annotations

import cProfile
import json
import pathlib
import pstats
import sys
import time

REPO = pathlib.Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "src"))

from benchmarks.competitive.semantic.portfolio import build_portfolio, digest_result


def main() -> None:
    cases = build_portfolio()
    results = []
    for case in cases:
        run_fn, targets = case.make_runner()
        # Verify deterministic execution once
        out0 = run_fn()
        digest = digest_result(out0)

        # Measure 3 unprofiled wall-clock iterations for clean end-to-end cost
        times_ms = []
        for _ in range(3):
            t0 = time.perf_counter()
            out = run_fn()
            dt = (time.perf_counter() - t0) * 1000.0
            assert digest_result(out) == digest
            times_ms.append(dt)
        median_ms = sorted(times_ms)[1]

        # Profile with cProfile to rank exclusive CPU hotspots
        prof = cProfile.Profile()
        prof.enable()
        run_fn()
        prof.disable()
        st = pstats.Stats(prof)
        hotspots = []
        total_tt = sum(v[2] for v in st.stats.values()) or 1e-9
        for (fname, lineno, funcname), (cc, nc, tt, ct, _) in sorted(
            st.stats.items(), key=lambda kv: kv[1][2], reverse=True
        )[:5]:
            hotspots.append({
                "func": funcname,
                "calls": nc,
                "exclusive_ms": round(tt * 1000.0, 3),
                "cumulative_ms": round(ct * 1000.0, 3),
                "exclusive_pct": round(100.0 * tt / total_tt, 1),
            })

        results.append({
            "name": case.name,
            "domain": case.domain,
            "is_control": case.is_control,
            "description": case.description,
            "digest": digest,
            "stock_median_ms": round(median_ms, 3),
            "top_hotspots": hotspots,
            "primary_exclusive_ms": hotspots[0]["exclusive_ms"] if hotspots else 0.0,
            "primary_hotspot": hotspots[0]["func"] if hotspots else "",
        })

    # Rank by end-to-end stock CPU cost descending
    ranked = sorted(results, key=lambda r: r["stock_median_ms"], reverse=True)
    out_path = pathlib.Path(__file__).with_name("stock_profile.json")
    out_path.write_text(json.dumps({
        "python_version": sys.version,
        "workload_count": len(ranked),
        "acceleratable_count": sum(1 for r in ranked if not r["is_control"]),
        "control_count": sum(1 for r in ranked if r["is_control"]),
        "workloads_ranked": ranked,
    }, indent=2) + "\n")

    print(f"Profiled {len(ranked)} independent workloads on stock CPython {sys.version.split()[0]}:")
    print(f"{'Workload':<26} {'Domain':<13} {'Ctrl':<5} {'Stock ms':>9} {'Top Exclusive Hotspot':<28} {'Excl%':>6}")
    for r in ranked:
        top = r["top_hotspots"][0] if r["top_hotspots"] else {"func": "-", "exclusive_pct": 0.0}
        print(
            f"{r['name']:<26} {r['domain']:<13} {'yes' if r['is_control'] else 'no':<5} "
            f"{r['stock_median_ms']:>9.2f} {top['func']:<28} {top['exclusive_pct']:>5.1f}%"
        )
    print(f"\nSaved raw profile to {out_path}")


if __name__ == "__main__":
    main()
