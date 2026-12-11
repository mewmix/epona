"""Paired compiler-free measurements for the Windows precedence workloads."""

import argparse
import json
import os
from pathlib import Path
import random
import statistics
import sys
import tempfile

from epona.lab import _run


CASES = {
    "squares": ([100_000], None),
    "bitwise": ([100_000], None),
    "count_bytes": ([], "byte_input"),
    "reduction": ([], "reduction_input"),
}
FEATURES = ("scalar-evolution", "prepared-sequences", "decimal-json")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline-src", type=Path, required=True)
    parser.add_argument("--candidate-src", type=Path, default=Path(__file__).resolve().parents[2] / "src")
    parser.add_argument("--blocks", type=int, default=5)
    parser.add_argument("--calls", type=int, default=40)
    parser.add_argument("--cpu", type=int)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.blocks < 1 or args.calls < 1:
        parser.error("blocks and calls must be positive")
    if args.cpu is not None and hasattr(os, "sched_setaffinity"):
        os.sched_setaffinity(0, {args.cpu})

    fixture = Path(__file__).resolve().parents[2] / "tests" / "optimization_workloads.py"
    variants = [("stock", "stock", (), ""),
                ("main-default", "accelerated", (), str(args.baseline_src.resolve())),
                ("main-all", "accelerated", FEATURES, str(args.baseline_src.resolve()))]
    for name, features in (("default", ()), *((f, (f,)) for f in FEATURES), ("all", FEATURES)):
        variants.append((f"candidate-{name}", "accelerated", features, str(args.candidate_src.resolve())))
    tasks = [(case, entry) for case in CASES for entry in variants]
    rng = random.Random(8144)
    rows = []
    with tempfile.TemporaryDirectory(prefix="epona-qualification-") as cache:
        for block in range(args.blocks):
            rng.shuffle(tasks)
            for case, (engine, mode, features, source) in tasks:
                operands, factory = CASES[case]
                request = dict(target=f"{fixture}:{case}", mode=mode, operands=operands, factory=factory,
                               features=features, jit=False, cache=cache, warmup=16, calls=args.calls)
                row = _run(request, pythonpath=source, timeout=120)
                rows.append(dict(row, engine=engine, case=case, block=block))

    summary = []
    for case in CASES:
        selected = [r for r in rows if r["case"] == case]
        assert len({r["last_digest"] for r in selected}) == 1, f"Output mismatch in {case}"
        for engine, *_ in variants:
            series = [r for r in selected if r["engine"] == engine]
            if engine.startswith("candidate-"):
                assert all(r["warm_native_hits"] == args.calls for r in series), (engine, case)
                kernel = {"squares": "poly_range_sum", "count_bytes": "count_byte_literal"}.get(case)
                if kernel:
                    assert all(any(f"kernel:core.direct.{kernel}" in opt["optimizations"]
                                   for opt in r["target_specializations"]) for r in series), (engine, case)
            summary.append(dict(case=case, engine=engine,
                                warm_ns=statistics.median(r["warm_ns_per_call"] for r in series),
                                first_ns=statistics.median(r["first_ns"] for r in series),
                                process_ns=statistics.median(r["process_ns"] for r in series)))
    args.output.write_text(json.dumps(dict(python=sys.version, platform=sys.platform, cpu=args.cpu,
                                          summary=summary, samples=rows), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
