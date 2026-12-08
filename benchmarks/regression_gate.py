"""Compare same-run benchmark results; do not compare hosted runners to old timings."""
from __future__ import annotations

import argparse
import json
import math
from pathlib import Path


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def check(base, head, *, tolerance):
    errors = []
    old = {r["name"]: r for r in base["workloads"]}
    new = {r["name"]: r for r in head["workloads"]}
    for name, row in old.items():
        if name not in new:
            errors.append(f"{name}: missing benchmark")
            continue
        candidate = new[name]
        if row.get("expect_native") and candidate.get("native_hits", 0) <= 0:
            errors.append(f"{name}: lost native execution")
        if row.get("category") == "rejected_honest":
            continue
        # Normalizing against stock CPython in each run reduces CPU-frequency
        # and runner variability. Tiny timings rounded to zero are not scored.
        values = [row.get("stock_wall_ms"), row.get("accel_wall_ms"),
                  candidate.get("stock_wall_ms"), candidate.get("accel_wall_ms")]
        if any(not isinstance(v, (int, float)) or not math.isfinite(v) or v <= 0 for v in values):
            errors.append(f"{name}: invalid timing data {values}")
            continue
        bs, ba, hs, ha = values
        ratio = (ha / hs) / (ba / bs)
        print(f"{name:40s} normalized runtime ratio={ratio:.3f}")
        if ratio > 1 + tolerance:
            errors.append(f"{name}: normalized runtime regressed {(ratio - 1):.1%}")
    for label in ("geomean_speedup_transparent_unmodified", "geomean_speedup_all"):
        before, after = base[label], head[label]
        if not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0 for v in (before, after)):
            errors.append(f"{label}: invalid aggregate")
        elif before / after > 1 + tolerance / 2:
            errors.append(f"{label}: {before}x -> {after}x")
    # Add absolute slack for noisy sub-millisecond/low-byte measurements.
    # These fields are mandatory in the full empirical suite.
    def upper(label, before, after, relative, slack):
        if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in (before, after)):
            errors.append(f"{label}: invalid metric")
            return
        limit = max(0, before) * (1 + relative) + slack
        print(f"{label}: {before} -> {after} (limit {limit:.2f})")
        if after > limit:
            errors.append(f"{label}: {before} -> {after} exceeds {limit:.2f}")

    upper("startup overhead (ms)", base["startup"]["startup_overhead_ms"],
          head["startup"]["startup_overhead_ms"], tolerance, 5)
    upper("scalar dispatch overhead (ns)", base["guard_overhead"]["delta_ns"],
          head["guard_overhead"]["delta_ns"], tolerance, 30)
    upper("fused comprehension traced peak (bytes)",
          base["memory_fused_comprehension_int_50k"]["accel"]["py_traced_peak_bytes"],
          head["memory_fused_comprehension_int_50k"]["accel"]["py_traced_peak_bytes"],
          tolerance, 4096)
    # Time-weighted coverage is noisy on shared runners; use a percentage-point
    # allowance rather than treating it as throughput or call-count coverage.
    before = base["coverage_instrumented"]["time_weighted_native_coverage"]
    after = head["coverage_instrumented"]["time_weighted_native_coverage"]
    if not (0 <= before <= 1 and 0 <= after <= 1) or before - after > 0.15:
        errors.append(f"time-weighted native coverage: {before:.1%} -> {after:.1%}")
    return errors


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("baseline")
    p.add_argument("candidate")
    p.add_argument("--tolerance", type=float, default=0.35)
    args = p.parse_args()
    if not 0 <= args.tolerance <= 1:
        p.error("tolerance must be between 0 and 1")
    errors = check(load(args.baseline), load(args.candidate), tolerance=args.tolerance)
    if errors:
        raise SystemExit("Performance regression gate failed:\n" + "\n".join(errors))
    print("Performance regression gate passed")


if __name__ == "__main__":
    main()
