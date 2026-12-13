"""Paired algorithm control for fused_json/campaign.py's distances fixture."""
import argparse
import hashlib
import json
import os
import random
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path


def original(data, centers, loads):
    points = loads(data)
    return [sum((p["value"] - q) ** 2 for p in points) for q in centers]


def factorized(data, centers, loads):
    points = loads(data)
    n = len(points)
    s1 = s2 = 0
    for p in points:
        x = p["value"]
        s1 += x
        s2 += x * x
    return [s2 - 2 * q * s1 + n * q * q for q in centers]


def fixture():
    return json.dumps([dict(value=i-2000, amount=i-2000, category=str(i%17),
                            active=bool(i%3)) for i in range(4096)]), [i-64 for i in range(128)]


def worker(mode):
    engine, algorithm = mode.split(":")
    if engine.startswith("cinder-"):
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        assert cinderx.jit.is_enabled()
        parser = engine.removeprefix("cinder-")
    else:
        parser = engine
    if parser == "stock":
        loads = json.loads
    elif parser == "fast":
        import fastsimdjson
        loads = fastsimdjson.loads
    elif parser == "orjson":
        import orjson
        loads = orjson.loads
    else:
        raise ValueError(parser)
    fn = {"original": original, "factorized": factorized}[algorithm]
    args = (*fixture(), loads)
    t = time.perf_counter_ns()
    result = fn(*args)
    first = time.perf_counter_ns() - t
    t = time.perf_counter_ns()
    for _ in range(4):
        actual = fn(*args)
    warm = (time.perf_counter_ns() - t) / 4
    assert actual == result
    row = dict(mode=mode, first_ns=first, warm_ns=warm,
               digest=hashlib.sha256(repr(result).encode()).hexdigest(), python=sys.version.split()[0])
    if engine.startswith("cinder-"):
        row["compiled"] = cinderx.jit.is_jit_compiled(fn)
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--worker")
    p.add_argument("--engines", nargs="+", default=["stock", "orjson"])
    p.add_argument("--blocks", type=int, default=7)
    p.add_argument("--output", type=Path, default=Path("algorithm-control.json"))
    args = p.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker)))
        return
    if hasattr(os, "sched_getaffinity"):
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    rng = random.Random(904)
    modes = [f"{engine}:{algorithm}" for engine in args.engines for algorithm in ("original", "factorized")]
    rows = []
    for block in range(args.blocks):
        rng.shuffle(modes)
        for mode in modes:
            t = time.perf_counter_ns()
            proc = subprocess.run([sys.executable, __file__, "--worker", mode], check=True,
                                  capture_output=True, text=True)
            elapsed = time.perf_counter_ns() - t
            rows.append(dict(json.loads(proc.stdout.splitlines()[-1]), block=block, process_ns=elapsed))
    assert len({row["digest"] for row in rows}) == 1
    by_mode = defaultdict(dict)
    for row in rows:
        by_mode[row["mode"]][row["block"]] = row
    baseline = by_mode["stock:original"]
    summary = {mode: {"warm_ns": statistics.median(r["warm_ns"] for r in samples.values()),
                      "process_ns": statistics.median(r["process_ns"] for r in samples.values()),
                      "warm_speedup": statistics.median(baseline[b]["warm_ns"]/r["warm_ns"] for b, r in samples.items()),
                      "process_speedup": statistics.median(baseline[b]["process_ns"]/r["process_ns"] for b, r in samples.items())}
               for mode, samples in by_mode.items()}
    args.output.write_text(json.dumps(dict(rows=rows, summary=summary), indent=2) + "\n")
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
