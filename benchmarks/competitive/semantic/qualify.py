"""Phase 10: Randomized paired fresh-process competitive qualification & ablation harness.

Compares on the independent 22-workload (12-domain) application portfolio:
  - stock             : Stock CPython 3.12.16
  - baseline_5475d18  : Qualified Phase 0 generalized-coverage checkpoint (5475d18)
  - candidate         : Current semantic-optimization-frontier (default: incremental=False, object_vm=False)
  - no_semantic       : Ablation with enable_semantic_ir=False
  - no_rewrites       : Ablation with enable_semantic_rewrites=False
  - with_incremental  : Ablation with opt-in enable_incremental=True
  - pypy              : PyPy 3.11 JIT

Outputs:
  - benchmarks/competitive/semantic/semantic_frontier.jsonl.gz (raw per-worker records)
  - benchmarks/competitive/semantic/semantic_frontier.csv      (per-workload summary table)
  - benchmarks/competitive/semantic/semantic_ablations.csv     (ablation summary table)
"""

from __future__ import annotations

import argparse
import csv
import gzip
import json
import math
import os
import pathlib
import random
import resource
import statistics
import subprocess
import sys
import time
from typing import Any

REPO = pathlib.Path(__file__).resolve().parents[3]
OUT_DIR = pathlib.Path(__file__).resolve().parent


def _run_worker(mode: str, case_name: str, warm_iters: int) -> dict[str, Any]:
    t_proc0 = time.perf_counter()
    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from benchmarks.competitive.semantic.portfolio import build_portfolio, digest_result

    case = next(c for c in build_portfolio() if c.name == case_name)
    run_fn, target_fns = case.make_runner()

    rt = None
    hook = None
    if mode in ("baseline_5475d18", "candidate", "no_semantic", "no_rewrites", "with_incremental"):
        import epona
        from epona import hook as _hook

        hook = _hook
        kw: dict[str, Any] = dict(
            enable_zig_jit=False,
            enable_object_vm=False,
            hot_threshold=2,
            loop_threshold=2,
        )
        if mode != "baseline_5475d18":
            kw["enable_semantic_ir"] = mode != "no_semantic"
            kw["enable_semantic_rewrites"] = mode != "no_rewrites"
            kw["enable_incremental"] = mode == "with_incremental"
        rt = epona.install(**kw)

    try:
        # Call 0: first invocation (may compile on cold MATH_NOW)
        t0 = time.perf_counter()
        out0 = run_fn()
        first_ms = (time.perf_counter() - t0) * 1000.0
        digest = digest_result(out0)

        # Call 1: second warmup call (triggers loop_threshold=2 compilation)
        out1 = run_fn()
        if digest_result(out1) != digest:
            raise AssertionError(f"digest mismatch on warmup call for {case_name}")

        # Steady-state warm iterations
        warm_samples: list[float] = []
        for _ in range(warm_iters):
            tw0 = time.perf_counter()
            out = run_fn()
            tw1 = time.perf_counter()
            if digest_result(out) != digest:
                raise AssertionError(f"digest mismatch on warm call for {case_name}")
            warm_samples.append((tw1 - tw0) * 1000.0)

        hits = 0
        guard_fails = 0
        compile_ms = 0.0
        strategies: list[str] = []
        if hook is not None:
            for tf in target_fns:
                st = hook.code_stats(tf.__code__) or {}
                hits += int(st.get("hits", 0))
                guard_fails += int(st.get("guard_fails", 0))
        if rt is not None:
            t3 = rt.stats().get("tier3", {})
            compile_ms = float(t3.get("total_compile_ms", 0.0))
            for rec in t3.get("functions", []):
                if rec.get("tier") != "rejected":
                    opts = rec.get("optimizations") or []
                    strategies.append(opts[0] if opts else str(rec.get("tier", "")))
    finally:
        if rt is not None:
            rt.uninstall()

    proc_ms = (time.perf_counter() - t_proc0) * 1000.0
    maxrss_kb = int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return {
        "mode": mode,
        "case": case.name,
        "domain": case.domain,
        "is_control": case.is_control,
        "digest": digest,
        "first_ms": round(first_ms, 4),
        "warm_ms": round(statistics.median(warm_samples), 4),
        "warm_samples_ms": [round(x, 4) for x in warm_samples],
        "proc_ms": round(proc_ms, 4),
        "compile_ms": round(compile_ms, 4),
        "hits": hits,
        "guard_fails": guard_fails,
        "strategy": ",".join(strategies) if strategies else ("python" if mode != "pypy" else "pypy_jit"),
        "maxrss_kb": maxrss_kb,
    }


def _geomean(vals: list[float]) -> float:
    pos = [v for v in vals if v > 0.0]
    if not pos:
        return 1.0
    return math.exp(sum(math.log(v) for v in pos) / len(pos))


def _spawn_worker(
    mode: str,
    case_name: str,
    warm_iters: int,
    *,
    cpython_exe: str,
    pypy_exe: str | None,
    baseline_src: str | None,
) -> dict[str, Any]:
    env = os.environ.copy()
    env["PYTHONHASHSEED"] = "0"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["EPONA_CACHE_DIR"] = "/tmp/epona_bench_cache"
    if mode == "pypy":
        assert pypy_exe is not None
        exe = pypy_exe
        env["PYTHONPATH"] = str(REPO)
    elif mode == "baseline_5475d18":
        assert baseline_src is not None
        exe = cpython_exe
        env["PYTHONPATH"] = f"{baseline_src}:{REPO}"
    elif mode == "stock":
        exe = cpython_exe
        env["PYTHONPATH"] = str(REPO)
    else:
        exe = cpython_exe
        env["PYTHONPATH"] = f"{REPO / 'src'}:{REPO}"

    t_wall0 = time.perf_counter()
    proc = subprocess.run(
        [exe, str(pathlib.Path(__file__).resolve()), "--worker", mode, "--case", case_name, "--warm-iters", str(warm_iters)],
        env=env,
        capture_output=True,
        text=True,
        check=True,
        timeout=120,
    )
    wall_proc_ms = (time.perf_counter() - t_wall0) * 1000.0
    rec = json.loads(proc.stdout.strip().splitlines()[-1])
    rec["wall_proc_ms"] = round(wall_proc_ms, 4)
    return rec


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--worker", type=str, default=None)
    parser.add_argument("--case", type=str, default=None)
    parser.add_argument("--warm-iters", type=int, default=5)
    parser.add_argument("--target-stock-ms", type=float, default=150.0)
    parser.add_argument("--blocks", type=int, default=3)
    parser.add_argument("--baseline-src", type=str, default="/tmp/epona_base_5475d18/src")
    parser.add_argument("--pypy", type=str, default="/tmp/pypy_bench/bin/python")
    args = parser.parse_args()

    if args.worker is not None:
        assert args.case is not None
        rec = _run_worker(args.worker, args.case, args.warm_iters)
        print(json.dumps(rec))
        return

    if str(REPO) not in sys.path:
        sys.path.insert(0, str(REPO))
    from benchmarks.competitive.semantic.portfolio import build_portfolio

    cases = build_portfolio()
    # Deterministic per-workload warm iteration count calibrated to ~target_stock_ms of stock CPython work
    # (same fixed iteration count used identically across stock, baseline, candidate, ablations, and PyPy).
    stock_prof_path = OUT_DIR / "stock_profile.json"
    stock_ms_map: dict[str, float] = {}
    if stock_prof_path.is_file():
        prof_data = json.loads(stock_prof_path.read_text())
        for w in prof_data.get("workloads_ranked", []):
            stock_ms_map[w["name"]] = float(w["stock_median_ms"])

    iters_by_case: dict[str, int] = {}
    for c in cases:
        sm = stock_ms_map.get(c.name, 5.0)
        if args.target_stock_ms > 0 and sm > 0:
            n_it = max(args.warm_iters, min(250, int(round(args.target_stock_ms / sm))))
        else:
            n_it = args.warm_iters
        iters_by_case[c.name] = n_it

    cpython_exe = sys.executable
    baseline_src = args.baseline_src if pathlib.Path(args.baseline_src).is_dir() else None
    pypy_exe = args.pypy if pathlib.Path(args.pypy).is_file() else None

    modes = ["stock"]
    if baseline_src:
        modes.append("baseline_5475d18")
    modes.extend(["candidate", "no_semantic", "no_rewrites", "with_incremental"])
    if pypy_exe:
        modes.append("pypy")

    print(f"Running {args.blocks} randomized paired blocks across {len(cases)} workloads x {len(modes)} modes ({len(cases)*len(modes)*args.blocks} fresh processes, target_stock_ms={args.target_stock_ms})...")
    rng = random.Random(20261214)
    records: list[dict[str, Any]] = []
    stock_digests: dict[str, str] = {}

    for block in range(args.blocks):
        pairs = [(c.name, m) for c in cases for m in modes]
        rng.shuffle(pairs)
        for case_name, mode in pairs:
            rec = _spawn_worker(
                mode,
                case_name,
                iters_by_case[case_name],
                cpython_exe=cpython_exe,
                pypy_exe=pypy_exe,
                baseline_src=baseline_src,
            )
            rec["warm_iters"] = iters_by_case[case_name]
            rec["block"] = block
            records.append(rec)
            if mode == "stock":
                stock_digests.setdefault(case_name, rec["digest"])
            if case_name in stock_digests and rec["digest"] != stock_digests[case_name]:
                if mode == "pypy" and case_name == "unsupported_float_strict":
                    rec["parity_note"] = "pypy_311_non_neumaier_float_sum"
                else:
                    raise RuntimeError(f"SEMANTIC MISMATCH in {mode}/{case_name}: {rec['digest']} != {stock_digests[case_name]}")
        print(f"  completed block {block + 1}/{args.blocks}")

    # Double-check all CPython/Epona digests against stock (MUST be strictly 0 mismatches)
    cpython_mismatches = sum(
        1 for r in records
        if r["mode"] != "pypy" and r["digest"] != stock_digests[r["case"]]
    )
    assert cpython_mismatches == 0, f"Found {cpython_mismatches} CPython/Epona semantic mismatches!"

    # Write raw JSONL.GZ archive
    raw_path = OUT_DIR / "semantic_frontier.jsonl.gz"
    with gzip.open(raw_path, "wt", encoding="utf-8") as gz:
        for r in records:
            gz.write(json.dumps(r) + "\n")

    # Aggregate median per (case, mode)
    by_cm: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for r in records:
        by_cm.setdefault((r["case"], r["mode"]), []).append(r)

    def med(case_name: str, mode: str, field: str) -> float:
        return statistics.median([x[field] for x in by_cm[(case_name, mode)]])

    # Write detailed per-workload CSV
    csv_path = OUT_DIR / "semantic_frontier.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "case", "domain", "is_control",
            "stock_warm_ms", "base_warm_ms", "cand_warm_ms", "pypy_warm_ms",
            "cand_vs_stock_warm", "base_vs_stock_warm", "pypy_vs_stock_warm",
            "stock_proc_ms", "cand_proc_ms", "cand_vs_stock_proc",
            "cand_first_ms", "cand_compile_ms", "cand_hits", "cand_guard_fails",
            "cand_rss_kb", "cand_strategy",
        ])
        for c in cases:
            sw = med(c.name, "stock", "warm_ms")
            bw = med(c.name, "baseline_5475d18", "warm_ms") if baseline_src else float("nan")
            cw = med(c.name, "candidate", "warm_ms")
            pw = med(c.name, "pypy", "warm_ms") if pypy_exe else float("nan")
            sp = med(c.name, "stock", "wall_proc_ms")
            cp = med(c.name, "candidate", "wall_proc_ms")
            cf = med(c.name, "candidate", "first_ms")
            cc = med(c.name, "candidate", "compile_ms")
            ch = int(med(c.name, "candidate", "hits"))
            cg = int(med(c.name, "candidate", "guard_fails"))
            crss = int(med(c.name, "candidate", "maxrss_kb"))
            cstrat = by_cm[(c.name, "candidate")][0]["strategy"]
            w.writerow([
                c.name, c.domain, int(c.is_control),
                round(sw, 4), round(bw, 4) if baseline_src else "", round(cw, 4), round(pw, 4) if pypy_exe else "",
                round(sw / cw, 3), round(sw / bw, 3) if baseline_src else "", round(sw / pw, 3) if pypy_exe else "",
                round(sp, 3), round(cp, 3), round(sp / cp, 3),
                round(cf, 4), round(cc, 4), ch, cg, crss, cstrat,
            ])

    # Write ablation summary CSV
    ab_path = OUT_DIR / "semantic_ablations.csv"
    with ab_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow([
            "mode", "all_warm_geomean", "all_proc_geomean",
            "nonctrl_warm_geomean", "nonctrl_proc_geomean",
            "control_overhead_pct", "profitable_hit_cases", "total_cases",
            "coverage_pct", "time_weighted_coverage_pct",
        ])
        total_stock_time = sum(med(c.name, "stock", "warm_ms") for c in cases)
        print("\n=== SUMMARY BY MODE (Mismatches: 0) ===")
        print(f"{'Mode':<18} {'Warm GM(all)':>12} {'Proc GM(all)':>12} {'Ctrl Ovhd%':>11} {'Prof Hits':>10} {'TW Cov%':>9}")
        for m in modes:
            if m == "stock":
                continue
            all_warm_ratios = [med(c.name, "stock", "warm_ms") / med(c.name, m, "warm_ms") for c in cases]
            all_proc_ratios = [med(c.name, "stock", "wall_proc_ms") / med(c.name, m, "wall_proc_ms") for c in cases]
            nc_warm_ratios = [med(c.name, "stock", "warm_ms") / med(c.name, m, "warm_ms") for c in cases if not c.is_control]
            nc_proc_ratios = [med(c.name, "stock", "wall_proc_ms") / med(c.name, m, "wall_proc_ms") for c in cases if not c.is_control]
            ctrl_ratios = [med(c.name, m, "warm_ms") / med(c.name, "stock", "warm_ms") for c in cases if c.is_control]
            ctrl_ovhd_pct = (_geomean(ctrl_ratios) - 1.0) * 100.0
            # Never count slower native execution as successful acceleration!
            prof_cases = [
                c for c in cases
                if (med(c.name, m, "hits") > 0 if m != "pypy" else True)
                and (med(c.name, "stock", "warm_ms") / med(c.name, m, "warm_ms")) > 1.05
            ]
            tw_cov = 100.0 * sum(med(c.name, "stock", "warm_ms") for c in prof_cases) / total_stock_time
            cov_pct = 100.0 * len(prof_cases) / len(cases)
            w.writerow([
                m, round(_geomean(all_warm_ratios), 4), round(_geomean(all_proc_ratios), 4),
                round(_geomean(nc_warm_ratios), 4), round(_geomean(nc_proc_ratios), 4),
                round(ctrl_ovhd_pct, 2), len(prof_cases), len(cases),
                round(cov_pct, 1), round(tw_cov, 1),
            ])
            print(
                f"{m:<18} {_geomean(all_warm_ratios):>11.3f}x {_geomean(all_proc_ratios):>11.3f}x "
                f"{ctrl_ovhd_pct:>+10.2f}% {len(prof_cases):>4}/{len(cases):<5} {tw_cov:>8.1f}%"
            )

    print("\n=== PER-WORKLOAD CANDIDATE VS BASELINE VS STOCK VS PYPY ===")
    print(f"{'Workload':<25} {'Stock':>8} {'Base':>8} {'Cand':>8} {'PyPy':>8} {'Cand/Stk':>9} {'Proc/Stk':>9} {'Hits':>5} {'Strategy'}")
    for c in cases:
        sw = med(c.name, "stock", "warm_ms")
        bw = med(c.name, "baseline_5475d18", "warm_ms") if baseline_src else 0.0
        cw = med(c.name, "candidate", "warm_ms")
        pw = med(c.name, "pypy", "warm_ms") if pypy_exe else 0.0
        sp = med(c.name, "stock", "wall_proc_ms")
        cp = med(c.name, "candidate", "wall_proc_ms")
        ch = int(med(c.name, "candidate", "hits"))
        st = by_cm[(c.name, "candidate")][0]["strategy"]
        print(
            f"{c.name:<25} {sw:>7.2f}m {bw:>7.2f}m {cw:>7.2f}m {pw:>7.2f}m "
            f"{sw/cw:>8.2f}x {sp/cp:>8.2f}x {ch:>5} {st}"
        )


if __name__ == "__main__":
    main()
