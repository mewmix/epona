"""Non-scoring diagnostics. Run with the same Python and seeds as measure.py."""
import argparse
import gzip
import json
import math
import os
import random
import resource
import subprocess
import sys
import time
import tracemalloc

from portfolio import setup


def convolve(a, b):
    out = [0] * (len(a) + len(b) - 1)
    for i, x in enumerate(a):
        for j, y in enumerate(b):
            offset = j + i
            product = y * x
            out[offset] += product
    return out


def timed(call, repeats):
    t = time.perf_counter_ns()
    for _ in range(repeats):
        value = call()
    return (time.perf_counter_ns() - t) / repeats, value


def worker(case, engine):
    runtime = None
    start = time.perf_counter_ns()
    if engine in ("main", "on"):
        import epona
        flags = dict(enable_record_loops=True, enable_normalized_convolution=True) if engine == "on" else {}
        runtime = epona.install(enable_zig_jit=False, **flags)
    row = dict(engine=engine, case=case, install_ns=time.perf_counter_ns() - start)
    if case == "polars":
        fn, args = setup(case)
        # Reconstruct the fixed fixture independently from its seed.
        samples = [[] for _ in range(40)]
        rng = random.Random(3024)
        for _ in range(12000):
            samples[rng.randrange(40)].append(rng.random()*80)
        ref = [math.fsum(xs)/len(xs) for xs in samples]
        outputs = [fn(*args) for _ in range(20)]
        for data in outputs:
            assert [r["hours"] for r in data] == list(range(40))
        row.update(unique=len(set(map(repr, outputs))),
                   max_abs_error=max(abs(record["rate"] - ref[i]) for data in outputs
                                     for i, record in enumerate(data)), outputs=outputs)
    elif case == "cost":
        fn, (rows,) = setup("stocktake")
        inputs = {"tiny": rows[:8], "dense": rows, "first_miss": rows.copy(), "last_miss": rows.copy()}
        class Custom:
            @property
            def price(self):
                return rows[0].price
            units = rows[0].units
        inputs["first_miss"][0] = Custom()
        inputs["last_miss"][-1] = Custom()
        row["first_tiny_ns"], _ = timed(lambda: fn(inputs["tiny"]), 1)
        row["warm_tiny_ns"], _ = timed(lambda: fn(inputs["tiny"]), 5000)
        row["first_dense_ns"], _ = timed(lambda: fn(rows), 1)
        for name, data in inputs.items():
            for _ in range(3):
                fn(data)
            row[name + "_ns"], row[name + "_value"] = timed(lambda: fn(data), 1000 if name == "tiny" else 20)
        row["recover_ns"], row["recover_value"] = timed(lambda: fn(rows), 20)
        tracemalloc.start()
        fn(rows)
        row["warm_peak_traced_bytes"] = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        if runtime:
            row["metadata"] = epona.hook.code_stats(fn.__code__)
    else:
        if case == "convolution":
            args = list(range(-160, 160)), list(range(-140, 220))
            fn = convolve
        else:
            fn, args = setup(case)
        if engine == "numpy":
            import numpy as np
            if case == "dispersion":
                fn = np.var
            elif case == "centroid":
                def fn(points):
                    x, weights = np.asarray(points).T
                    return np.average(x, weights=weights)
            else:
                fn = np.convolve
        row["first_ns"], _ = timed(lambda: fn(*args), 1)
        for _ in range(5):
            fn(*args)
        row["warm_ns"], value = timed(lambda: fn(*args), 20)
        row["value"] = list(map(int, value)) if case == "convolution" else float(value)
        if runtime:
            row["metadata"] = epona.hook.code_stats(fn.__code__)
        if engine == "numpy":
            arrays = tuple(map(np.asarray, args))
            row["preconverted_ns"], _ = timed(lambda: fn(*arrays), 20)
    row["rss_kib"] = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if runtime:
        epona.uninstall()
    return row


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=2)
    parser.add_argument("--main")
    parser.add_argument("--candidate")
    parser.add_argument("--output")
    p = parser.parse_args()
    if p.worker:
        print(json.dumps(worker(*p.worker)))
    else:
        rng = random.Random(3024)
        paths = dict(stock="", main=p.main, on=p.candidate, numpy="")
        with gzip.open(p.output, "wt") as out:
            for block in range(5):
                tasks = [(c, e) for c in ("polars", "cost", "convolution", "dispersion", "centroid")
                         for e in paths if e != "numpy" or c not in ("cost", "polars")]
                rng.shuffle(tasks)
                for case, mode in tasks:
                    env = dict(os.environ, PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1",
                               POLARS_MAX_THREADS="1", PYTHONPATH=paths[mode])
                    start = time.perf_counter_ns()
                    result = subprocess.check_output([sys.executable, __file__, "--worker", case, mode], env=env)
                    elapsed = time.perf_counter_ns() - start
                    print(json.dumps(dict(json.loads(result), block=block, process_ns=elapsed)), file=out)
