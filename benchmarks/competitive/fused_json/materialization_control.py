"""Separate parser-only vs Python materialization control on the branch fixture.

This deliberately uses the same native parser in both paths. Validation-only
does not return a Python object graph; the timing difference is not a direct
measurement of any individual allocation or C++ function.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

from validate_local import fixture


def worker(mode, rows, calls):
    from epona.native_loader import hook

    data, = fixture("decode", rows, 128)
    reference = json.loads(data)
    digest = hashlib.sha256(repr(reference).encode()).hexdigest()
    if mode == "validate":
        fn = hook._json_validate
        expected = True
    elif mode in ("scanner", "known-hash"):
        factory = hook._json_scanner if mode == "scanner" else hook._json_scanner_known_hash
        scanner = factory(json._default_decoder.scan_once)
        fn = lambda data: scanner(data, 0)
        expected = (reference, len(data))
    else:
        raise ValueError(mode)
    before = hook._json_stats()
    tick = time.perf_counter_ns()
    result = fn(data)
    first = time.perf_counter_ns() - tick
    assert result == expected
    times = []
    for _ in range(calls):
        # Discard the preceding output before timing the next allocation.
        # Destruction is separately timed below.
        tick = time.perf_counter_ns()
        del result
        released = time.perf_counter_ns() - tick
        tick = time.perf_counter_ns()
        result = fn(data)
        times.append((time.perf_counter_ns() - tick, released))
    after = hook._json_stats()
    assert result == expected
    delta = {k: v-before[k] for k,v in after.items()}
    assert delta["parsed"] == calls+1, delta
    assert delta["materialized"] == (calls+1 if mode != "validate" else 0), delta
    assert delta["projected"] == 0, delta
    return dict(mode=mode, rows=rows, input_bytes=len(data.encode()), digest=digest,
                first_ns=first, samples_ns=times, native=delta,
                warm_ns=statistics.median(t[0] for t in times),
                release_ns=statistics.median(t[1] for t in times))


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--worker", choices=("validate", "scanner", "known-hash"))
    p.add_argument("--rows", type=int, default=4096)
    p.add_argument("--calls", type=int, default=16)
    p.add_argument("--blocks", type=int, default=7)
    p.add_argument("--output", type=Path)
    args = p.parse_args()
    if min(args.rows, args.calls, args.blocks) < 1:
        p.error("positive rows, calls and blocks required")
    if args.worker:
        print(json.dumps(worker(args.worker, args.rows, args.calls)))
        return
    if args.output is None:
        p.error("--output required")
    rng = random.Random(904)
    from epona.native_loader import hook

    modes = ["validate", "scanner"]
    if hasattr(hook, "_json_scanner_known_hash"):
        modes.append("known-hash")
    env = dict(os.environ, EPONA_SIMD_JSON="")
    env.pop("PYTHONPATH", None)
    env["PYTHONNOUSERSITE"] = "1"
    records = []
    for block in range(args.blocks):
        rng.shuffle(modes)
        for mode in modes:
            proc = subprocess.run([sys.executable, __file__, "--worker", mode,
                                   "--rows", str(args.rows), "--calls", str(args.calls)],
                                  env=env, capture_output=True, text=True, timeout=120)
            if proc.returncode:
                raise RuntimeError(proc.stderr)
            records.append(dict(json.loads(proc.stdout), block=block))
    assert len({r["digest"] for r in records}) == 1
    summary = {mode: {k: statistics.median(r[k] for r in records if r["mode"] == mode)
                      for k in ("first_ns", "warm_ns", "release_ns")} for mode in modes}
    pairs = [{r["mode"]: r for r in records if r["block"] == b} for b in range(args.blocks)]
    report = dict(rows=records, summary=summary,
                  paired_extra_ns=statistics.median(p["scanner"]["warm_ns"]-p["validate"]["warm_ns"] for p in pairs),
                  interpretation="Scanner minus validation includes graph construction and scanner overhead, not an isolated allocation profile.")
    if "known-hash" in modes:
        ratios = [p["scanner"]["warm_ns"]/p["known-hash"]["warm_ns"] for p in pairs]
        report["known_hash_comparison"] = dict(
            paired_speedup=statistics.median(ratios),
            ratios=ratios,
            paired_savings_ns=statistics.median(p["scanner"]["warm_ns"]-p["known-hash"]["warm_ns"] for p in pairs))
    args.output.write_text(json.dumps(report, indent=2)+"\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
