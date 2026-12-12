"""Focused first-hit and warm checks for reduction forms outside the indexed panel."""

import argparse
import gc
import itertools
import json
import os
import random
import statistics
import subprocess
import sys
from pathlib import Path
from time import perf_counter_ns

from bitset_algebra import overlap
from bitset_reference import real_sets
from indexed_aggregation import ROOT, digest
from workloads import setup


def generated_counts(names, queries):
    return [sum(1 for name in names if name == query) for query in queries]


def affine_generator(start, stop, step, scale, bias):
    return sum(scale * i + bias for i in range(start, stop, step))


def squares_generator(n):
    return sum(i * i for i in range(n))


def squares_list(n):
    return sum([i * i for i in range(n)])


def worker(mode):
    sys.path.insert(0, str(ROOT / "tests"))
    from optimization_workloads import squares

    files = [frozenset(row) for row in json.load(sys.stdin)]
    names = [s for row in files[:8] for s in sorted(row)][:2048]
    queries = sorted(files[9])[:128]
    affine, params = setup("range_affine")
    cases = [(overlap, (files, list(itertools.combinations(range(len(files)), 2)))),
             (generated_counts, (names, queries)), (affine, params), (affine_generator, params[:-1]),
             (squares, (100_000,)), (squares_generator, (100_000,)), (squares_list, (100_000,))]
    runtime = None
    if mode != "stock":
        import epona
        runtime = epona.install(enable_disk_cache=False, enable_zig_jit=False)

    def hits(fn):
        return (epona.hook.code_stats(fn.__code__) or {}).get("hits", 0) if runtime else 0

    samples = []
    for fn, args in cases:
        gc.collect()
        start = perf_counter_ns()
        first = fn(*args)
        first_ns = perf_counter_ns() - start
        first_hits = hits(fn)
        for _ in range(3):
            assert fn(*args) == first
        before = hits(fn)
        calls = 12 if not before or fn in (overlap, generated_counts) else 500
        start = perf_counter_ns()
        for _ in range(calls):
            last = fn(*args)
        warm_ns = (perf_counter_ns() - start) / calls
        warm_hits = hits(fn) - before
        assert last == first and type(last) is type(first)
        if mode == "candidate":
            assert first_hits == 1 and warm_hits == calls, (fn.__name__, first_hits, warm_hits)
        samples.append(dict(case=fn.__name__, first_ns=first_ns, warm_ns=warm_ns, calls=calls,
                            first_hits=first_hits, warm_hits=warm_hits, sha256=digest(first)))
    if runtime:
        runtime.uninstall()
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker")
    parser.add_argument("--previous-src", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(worker(args.worker)))
        return
    if not args.previous_src or not args.output:
        parser.error("supply --previous-src and --output")
    if hasattr(os, "sched_getaffinity"):
        os.sched_setaffinity(0, {min(os.sched_getaffinity(0))})
    inputs = json.dumps([sorted(row) for row in real_sets()]).encode()
    sources = {"stock": None, "previous": args.previous_src.resolve(), "candidate": ROOT / "src"}
    runs = []
    rng = random.Random(14053)
    for block in range(5):
        for mode in rng.sample(list(sources), len(sources)):
            env = dict(os.environ, PYTHONPATH=str(sources[mode] or ""), PYTHONHASHSEED="0")
            raw = subprocess.check_output([sys.executable, __file__, "--worker", mode], input=inputs, env=env)
            runs.append(dict(block=block, mode=mode, samples=json.loads(raw)))
    for i, sample in enumerate(runs[0]["samples"]):
        assert len({r["samples"][i]["sha256"] for r in runs}) == 1
        print(sample["case"], *(round(statistics.median(r["samples"][i][key] for r in runs if r["mode"] == mode))
                                for key in ("first_ns", "warm_ns") for mode in sources))
    args.output.write_text(json.dumps(runs, indent=2) + "\n")


if __name__ == "__main__":
    main()
