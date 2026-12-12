"""Paired complete-call measurements using the prepared-set and independent fixtures."""

import argparse
import hashlib
import importlib.metadata as metadata
import json
import os
import platform
import random
import statistics
import subprocess
import sys
from pathlib import Path
from time import perf_counter_ns

ROOT = Path(__file__).resolve().parents[2]


def symbol_frequency(symbols, names):
    return [sum([1 for symbol in symbols if symbol == name]) for name in names]


def trailing_volume(observations, windows):
    result = []
    for start, stop in windows:
        total = 0
        for day, volume in observations:
            if start <= day < stop:
                total += volume
        result.append(total)
    return result


def dependency_bytes(declarations, dependencies):
    result = []
    for name in dependencies:
        total = 0
        for target, size in declarations:
            if target == name:
                total += size
        result.append(total)
    return result


def notional_cents(volumes, prices):
    return [sum([shares * price for shares in volumes]) for price in prices]


WORKLOADS = (symbol_frequency, trailing_volume, dependency_bytes, notional_cents)


def squared_error(lengths, centers):
    return [sum((length - center) ** 2 for length in lengths) for center in centers]


def pairwise_spread(left, right):
    total = 0
    for x in left:
        for y in right:
            total += (x - y) * (x - y)
    return total


def moment_fixtures():
    from bitset_reference import real_sets

    # One observation per distinct identifier per stdlib module. Use actual
    # identifier lengths as candidate centers, with repetitions and order intact.
    lengths = [len(name) for names in real_sets() for name in sorted(names)]
    random.Random(2718).shuffle(lengths)
    return [(lengths[:1024], lengths[1024:1536])] * 3


def fixtures():
    import numpy as np
    from bitset_reference import real_sets
    from packaging.requirements import Requirement
    from packaging.utils import canonicalize_name

    # Same stdlib token corpus as bitset_algebra. One record per file/name.
    files = real_sets()
    symbols = [s for file in files for s in sorted(file)]
    names = sorted(set.union(set(), *files))
    # Matplotlib's bundled historical GOOG daily prices and share volumes.
    path = metadata.distribution("matplotlib").locate_file("matplotlib/mpl-data/sample_data/goog.npz")
    with np.load(path, allow_pickle=False) as archive:
        data = archive["price_data"]
    days = data["date"].astype("int64").tolist()
    volumes = data["volume"].tolist()
    prices = [round(close * 100) for close in data["close"].tolist()]
    # Include optional Requires-Dist declarations as metadata, independent of marker evaluation.
    declarations = sorted((canonicalize_name(Requirement(raw).name), len(raw.encode()))
                          for d in metadata.distributions() for raw in d.requires or ())
    rng = random.Random(2718)
    rng.shuffle(declarations)
    rng.shuffle(symbols)
    return [(symbols[:4096], names[:512]),
            (list(zip(days, volumes)), [(day - 29, day + 1) for day in days]),
            (declarations, sorted({name for name, _ in declarations})),
            (volumes, prices)]


def digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()


def worker(mode, workloads=WORKLOADS, strategies=("hash", "prefix", "hash", "factor")):
    batches = json.load(sys.stdin)
    start = perf_counter_ns()
    runtime = None
    if mode != "stock":
        import epona
        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        runtime = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    installed = perf_counter_ns() - start
    samples = []
    for fn, (rows, probes) in zip(workloads, batches, strict=True):
        def stats():
            return (epona.hook.code_stats(fn.__code__) or {}) if runtime else {}

        for divisor in (1, 2, 4, 0):
            n, m = (len(rows) // divisor, len(probes) // divisor) if divisor else (4, 3)
            a, b = rows[:n], probes[:m]
            calls = 18 if divisor else 1000
            start = perf_counter_ns()
            first = fn(a, b)
            middle = perf_counter_ns()
            first_hits = stats().get("hits", 0) if divisor == 1 else None
            second_start = perf_counter_ns()
            second = fn(a, b)
            end = perf_counter_ns()
            before = stats()
            t0 = perf_counter_ns()
            for _ in range(calls):
                result = fn(a, b)
            elapsed = perf_counter_ns() - t0
            after = stats()
            assert first == second == result
            counters = {k: after.get(k, 0) - before.get(k, 0) for k in ("hits", "guard_fails")}
            if mode == "candidate":
                if divisor == 1:
                    assert first_hits == 1, (fn, first_hits)
                assert counters["hits"] == (calls if divisor else 0), (fn, divisor, counters)
            samples.append(dict(case=fn.__name__, n=n, m=m, calls=calls, first_ns=middle-start,
                                first_hits=first_hits, second_ns=end-second_start, warm_ns=elapsed/calls,
                                sha256=digest(result), **counters))
    decisions = []
    if runtime:
        names = {fn.__name__ for fn in workloads}
        decisions = [row for row in runtime.stats()["tier3"]["functions"]
                     if row["qualname"].split(".")[-1] in names]
        if mode == "candidate":
            for fn, strategy in zip(workloads, strategies, strict=True):
                assert any(row["qualname"].split(".")[-1] == fn.__name__ and
                           f"aggregation:{strategy}" in row["optimizations"] for row in decisions)
        runtime.uninstall()
    return dict(install_ns=installed, samples=samples, decisions=decisions)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker")
    parser.add_argument("--moments", action="store_true")
    parser.add_argument("--baseline-src", type=Path)
    parser.add_argument("--previous-src", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--blocks", type=int, default=5)
    args = parser.parse_args()
    if args.worker:
        if args.moments:
            result = worker(args.worker, (squared_error, pairwise_spread, notional_cents),
                            ("moments", "moments", "factor"))
        else:
            result = worker(args.worker)
        print(json.dumps(result))
        return
    if not args.baseline_src or not args.output:
        parser.error("supply --baseline-src and --output")
    cpu = None
    if hasattr(os, "sched_getaffinity"):
        cpu = min(os.sched_getaffinity(0))
        os.sched_setaffinity(0, {cpu})
    inputs = json.dumps(moment_fixtures() if args.moments else fixtures()).encode()
    sources = {"stock": None, "main": args.baseline_src.resolve()}
    if args.previous_src:
        sources["previous"] = args.previous_src.resolve()
    sources["candidate"] = ROOT / "src"
    runs = []
    rng = random.Random(14053)
    for block in range(args.blocks):
        order = list(sources)
        rng.shuffle(order)
        for mode in order:
            env = dict(os.environ, PYTHONPATH=str(sources[mode] or ""), PYTHONHASHSEED="0")
            start = perf_counter_ns()
            command = [sys.executable, __file__, "--worker", mode]
            if args.moments:
                command.append("--moments")
            raw = subprocess.check_output(command, input=inputs, env=env)
            runs.append(dict(block=block, mode=mode, process_ns=perf_counter_ns()-start, **json.loads(raw)))
    for mode in sources:
        print(mode, "process ms", statistics.median(r["process_ns"] for r in runs if r["mode"] == mode) / 1e6)
    for i, sample in enumerate(runs[0]["samples"]):
        assert len({r["samples"][i]["sha256"] for r in runs}) == 1
        medians = [statistics.median(r["samples"][i]["warm_ns"] for r in runs if r["mode"] == mode)
                   for mode in sources]
        print(sample["case"], sample["n"], sample["m"], *map(round, medians),
              *(round(t / medians[-1], 2) for t in medians[:-1]))
    revisions = {mode: subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=path, text=True).strip()
                 for mode, path in sources.items() if path}
    versions = {} if args.moments else {pkg: metadata.version(pkg) for pkg in ("matplotlib", "numpy", "packaging")}
    report = dict(cpu=cpu, platform=platform.platform(), python=sys.version, revisions=revisions, versions=versions,
                  input_sha256=hashlib.sha256(inputs).hexdigest(), runs=runs)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
