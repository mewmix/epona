"""Compare same-runner benchmark results; support repeated interleaved pairs."""
from __future__ import annotations

import argparse
import json
import math
import statistics
from pathlib import Path
from typing import Any


def load(path: str | Path) -> dict[str, Any]:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _finite_pos(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0


def _finite_num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def check_pairs(
    bases: list[dict[str, Any]],
    heads: list[dict[str, Any]],
    *,
    tolerance: float,
) -> list[str]:
    """Gate repeated interleaved baseline/candidate runs without weakening real regression checks.

    Every individual candidate run must satisfy structural completeness, valid positive timings,
    and native execution (`native_hits > 0` for `expect_native` workloads). Timing ratios are
    paired per interleaved round and aggregated by median to suppress single-run VM/scheduler
    spikes while preserving full sensitivity to persistent regressions.
    """
    if not bases or not heads or len(bases) != len(heads):
        return [f"invalid paired run counts: baseline={len(bases)}, candidate={len(heads)}"]

    errors: list[str] = []
    n_pairs = len(bases)

    # Canonical workload list from baseline[0], verified across every baseline/candidate run.
    base0_rows = {r["name"]: r for r in bases[0].get("workloads", [])}
    if not base0_rows:
        return ["baseline[0]: empty workloads"]

    base_maps = [{r["name"]: r for r in b.get("workloads", [])} for b in bases]
    head_maps = [{r["name"]: r for r in h.get("workloads", [])} for h in heads]

    for name, ref_row in base0_rows.items():
        ratios: list[float] = []
        valid_all = True
        for idx in range(n_pairs):
            b_row = base_maps[idx].get(name)
            h_row = head_maps[idx].get(name)
            if b_row is None:
                errors.append(f"{name}: missing benchmark in baseline[{idx}]")
                valid_all = False
                continue
            if h_row is None:
                errors.append(f"{name}: missing benchmark in candidate[{idx}]")
                valid_all = False
                continue
            if b_row.get("expect_native") and h_row.get("native_hits", 0) <= 0:
                errors.append(f"{name}: lost native execution in candidate[{idx}]")
            if ref_row.get("category") == "rejected_honest":
                continue
            values = [
                b_row.get("stock_wall_ms"),
                b_row.get("accel_wall_ms"),
                h_row.get("stock_wall_ms"),
                h_row.get("accel_wall_ms"),
            ]
            if not all(_finite_pos(v) for v in values):
                errors.append(f"{name}: invalid timing data in pair[{idx}] {values}")
                valid_all = False
                continue
            bs, ba, hs, ha = values
            ratios.append((ha / hs) / (ba / bs))

        if ref_row.get("category") == "rejected_honest" or not valid_all or not ratios:
            continue

        med_ratio = statistics.median(ratios)
        detail = ",".join(f"{r:.3f}" for r in ratios)
        if n_pairs == 1:
            print(f"{name:40s} normalized runtime ratio={med_ratio:.3f}")
        else:
            print(f"{name:40s} normalized runtime median={med_ratio:.3f} (pairs=[{detail}])")
        if med_ratio > 1 + tolerance:
            errors.append(
                f"{name}: normalized runtime regressed {(med_ratio - 1):.1%} "
                f"(median={med_ratio:.3f}, pairs=[{detail}])"
            )

    for label in ("geomean_speedup_transparent_unmodified", "geomean_speedup_all"):
        b_vals = [b.get(label) for b in bases]
        h_vals = [h.get(label) for h in heads]
        if not all(_finite_pos(v) for v in b_vals + h_vals):
            errors.append(f"{label}: invalid aggregate")
            continue
        before = statistics.median(b_vals)
        after = statistics.median(h_vals)
        if before / after > 1 + tolerance / 2:
            errors.append(f"{label}: {before:.2f}x -> {after:.2f}x")

    # Add absolute slack for noisy sub-millisecond/low-byte measurements.
    # These fields are mandatory in the full empirical suite.
    def upper_series(label: str, b_vals: list[Any], h_vals: list[Any], relative: float, slack: float) -> None:
        if not all(_finite_num(v) for v in b_vals + h_vals):
            errors.append(f"{label}: invalid metric")
            return
        before = statistics.median(b_vals)
        after = statistics.median(h_vals)
        limit = max(0.0, before) * (1 + relative) + slack
        print(f"{label}: {before:.2f} -> {after:.2f} (limit {limit:.2f})")
        if after > limit:
            errors.append(f"{label}: {before:.2f} -> {after:.2f} exceeds {limit:.2f}")

    upper_series(
        "startup overhead (ms)",
        [b.get("startup", {}).get("startup_overhead_ms") for b in bases],
        [h.get("startup", {}).get("startup_overhead_ms") for h in heads],
        tolerance,
        5.0,
    )
    upper_series(
        "scalar dispatch overhead (ns)",
        [b.get("guard_overhead", {}).get("delta_ns") for b in bases],
        [h.get("guard_overhead", {}).get("delta_ns") for h in heads],
        tolerance,
        30.0,
    )
    upper_series(
        "fused comprehension traced peak (bytes)",
        [b.get("memory_fused_comprehension_int_50k", {}).get("accel", {}).get("py_traced_peak_bytes") for b in bases],
        [h.get("memory_fused_comprehension_int_50k", {}).get("accel", {}).get("py_traced_peak_bytes") for h in heads],
        tolerance,
        4096.0,
    )

    b_covs = [b.get("coverage_instrumented", {}).get("time_weighted_native_coverage") for b in bases]
    h_covs = [h.get("coverage_instrumented", {}).get("time_weighted_native_coverage") for h in heads]
    if not all(_finite_num(v) and 0 <= v <= 1 for v in b_covs + h_covs):
        errors.append("time-weighted native coverage: invalid metric")
    else:
        before_cov = statistics.median(b_covs)
        after_cov = statistics.median(h_covs)
        if before_cov - after_cov > 0.15:
            errors.append(f"time-weighted native coverage: {before_cov:.1%} -> {after_cov:.1%}")

    return errors


def check(base: dict[str, Any], head: dict[str, Any], *, tolerance: float) -> list[str]:
    return check_pairs([base], [head], tolerance=tolerance)


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("positional", nargs="*", help="Optional single-pair <baseline.json> <candidate.json>")
    p.add_argument("--baseline", nargs="+", help="One or more baseline JSON files (paired with --candidate)")
    p.add_argument("--candidate", nargs="+", help="One or more candidate JSON files (paired with --baseline)")
    p.add_argument("--tolerance", type=float, default=0.35)
    args = p.parse_args()
    if not 0 <= args.tolerance <= 1:
        p.error("tolerance must be between 0 and 1")

    if args.baseline or args.candidate:
        if args.positional or not args.baseline or not args.candidate:
            p.error("use either positional <baseline> <candidate> OR both --baseline and --candidate")
        base_paths = args.baseline
        cand_paths = args.candidate
    elif len(args.positional) == 2:
        base_paths = [args.positional[0]]
        cand_paths = [args.positional[1]]
    else:
        p.error("provide either <baseline> <candidate> or --baseline ... --candidate ...")

    if len(base_paths) != len(cand_paths):
        p.error(f"mismatched pair counts: {len(base_paths)} baseline vs {len(cand_paths)} candidate")

    errors = check_pairs(
        [load(bp) for bp in base_paths],
        [load(cp) for cp in cand_paths],
        tolerance=args.tolerance,
    )
    if errors:
        raise SystemExit("Performance regression gate failed:\n" + "\n".join(errors))
    print("Performance regression gate passed")


if __name__ == "__main__":
    main()
