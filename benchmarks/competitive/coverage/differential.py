"""Fresh-process bitwise and exception-argument oracle for ordered scalar programs."""
import hashlib
import json
import os
import random
import struct
import subprocess
import sys


def variance(data):
    average = sum(data) / len(data)
    squares = 0.0
    for x in data:
        diff = x - average
        squares += diff * diff
    return squares / len(data)


def weighted(rows):
    numerator = denominator = 0.0
    for x, w in rows:
        numerator += x * w
        denominator += w
    return numerator / denominator


def integral(samples):
    area = 0.0
    for left, right, width in samples:
        area = area + (left + right) * width / 2.0
    return area


def iterate(rows):
    state = -0.0
    for row in rows:
        if row["tag"] is None:
            continue
        state = (state + row["delta"]) * row["factor"]
    return state


def run(mode):
    if mode == "on":
        import epona
        runtime = epona.install(enable_record_loops=True, enable_zig_jit=False)
    rng = random.Random(187)
    results = []
    edges = [0.0, -0.0, 1e-320, 1e300, -1e300, float("inf"), float("-inf"),
             float("nan"), 2**29, -(2**29), 2**100, None, "missing"]
    for i in range(240):
        n = rng.randrange(128, 700)
        values = [rng.uniform(-20, 20) for _ in range(n)]
        weights = [rng.uniform(-10, 10) for _ in range(n)]
        if i % 3 == 1:
            values[rng.randrange(n)] = rng.choice(edges)
        if i % 4 == 2:
            weights[-1] = rng.choice(edges)
        if i % 17 == 16:
            weights = [0.0] * n
        cases = ((variance, values), (weighted, list(zip(values, weights))),
                 (integral, [(x, y, j % 19) for j, (x, y) in enumerate(zip(values, weights))]),
                 (iterate, [dict(delta=x, factor=y, tag=None if j % 3 else "ok")
                            for j, (x, y) in enumerate(zip(values, weights))]))
        for fn, arg in cases:
            try:
                value = fn(arg)
            except Exception as exc:
                results.append((type(exc).__name__, repr(exc.args)))
            else:
                results.append((type(value).__name__, struct.pack(">d", value).hex()))
    stats = {}
    if mode == "on":
        for fn, _ in cases:
            stats[fn.__name__] = epona.hook.code_stats(fn.__code__)
        epona.uninstall()
    print(json.dumps([results, stats]))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        run(sys.argv[1])
    else:
        def probe(mode):
            return json.loads(subprocess.check_output([sys.executable, __file__, mode],
                              env=dict(os.environ, PYTHONHASHSEED="0")))

        expected, _ = probe("stock")
        observed, stats = probe("on")
        mismatches = [(i, x, y) for i, (x, y) in enumerate(zip(expected, observed)) if x != y]
        print(json.dumps(dict(cases=len(expected), exceptions=sum(x[0] != "float" for x in expected),
                              sha256=hashlib.sha256(json.dumps(expected).encode()).hexdigest(),
                              mismatches=mismatches, stats=stats), indent=2))
        assert expected == observed and all(item["hits"] for item in stats.values())
