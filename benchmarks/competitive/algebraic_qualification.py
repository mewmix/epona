"""Fresh-process, interleaved exact algebraic panels. Times in nanoseconds."""
from bisect import bisect_left, bisect_right
from collections import defaultdict
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
from time import perf_counter_ns as clock

HERE = Path(__file__).resolve()


def absolute(xs, qs):
    return [sum(abs(x-q) for x in xs) for q in qs]


def hinge(xs, qs):
    return [sum(max(x-q, 0)**2 for x in xs) for q in qs]


def minimum(xs, qs):
    return [sum(min(x, q) for x in xs) for q in qs]


def clipped(xs, qs):
    return [sum(min(max(x-q, -3), 7) for x in xs) for q in qs]


def conditional(xs, qs):
    return [sum(x*x if x <= q else q for x in xs) for q in qs]


def filtered(xs, qs):
    return [sum(x*x for x in xs if x < q) for q in qs]


def weighted(values, weights, centers):
    return [sum(w * (v - q)**2 for v, w in zip(values, weights)) for q in centers]


def weighted_abs(rows, centers):
    return [sum(w * abs(v - q) for v, w in rows) for q in centers]


def vector(rows, centers):
    return [sum((x-a)**2 + (y-b)**2 for x, y in rows) for a, b in centers]


def bilinear(rows, centers):
    return [sum(x*a + y*b for x, y in rows) for a, b in centers]


def pair_distance(xs):
    total = 0
    for i in range(len(xs)):
        for j in range(i+1, len(xs)):
            total += abs(xs[j] - xs[i])
    return total


def inversions(xs):
    total = 0
    for i in range(len(xs)):
        for j in range(i+1, len(xs)):
            if xs[i] > xs[j]:
                total += 1
    return total


def overlaps(rows, windows):
    return [sum(1 for a, b in rows if a <= hi and lo <= b) for lo, hi in windows]


def weighted_overlap(rows, windows):
    return [sum(w for a, b, w in rows if a <= hi and lo <= b) for lo, hi in windows]


def grouped_square(rows, queries):
    return [sum((v-q)**2 for k, v in rows if k == target) for target, q in queries]


def semi(rows, queries):
    return sum(1 for q in queries if q in rows)


def anti(rows, queries):
    return sum(1 for q in queries if q not in rows)


CASES = (absolute, hinge, minimum, clipped, conditional, filtered, weighted, weighted_abs,
         vector, bilinear, pair_distance, inversions, overlaps, weighted_overlap, grouped_square, semi, anti)
SIZES = [(1024, 512, False), (256, 512, False), (1024, 128, False), (512, 256, True),
         (64, 64, False), (4, 3, False)]


def inputs(n, m, skew):
    rng = random.Random(701)
    return tuple([0 if skew and rng.randrange(10) else rng.randrange(-128, 128)
                  for _ in range(k)] for k in (n, n, m, m))


def arguments(i, x, w, q, r):
    if i == 6:
        return x, w, q
    if i == 7:
        return list(zip(x, w)), q
    if i in (8, 9, 14):
        return list(zip(x, w)), list(zip(q, r))
    if i in (10, 11):
        return (x,)
    if i in (12, 13):
        rows = [(min(a,b), max(a,b)) + ((b,) if i == 13 else ()) for a,b in zip(x,w)]
        return rows, [(min(a,b), max(a,b)) for a,b in zip(q,r)]
    return x, q


def prefix(pairs):
    keys, mass, sums, squares = [], [0], [0], [0]
    for v, w in sorted(pairs):
        keys.append(v)
        mass.append(mass[-1]+w)
        sums.append(sums[-1]+v*w)
        squares.append(squares[-1]+v*v*w)
    return keys, mass, sums, squares


def manual(i, *args):
    x = args[0]
    qs = args[-1]
    n = len(x)
    if i == 6:
        w = args[1]
        s, t, u = sum(w), sum(a*b for a,b in zip(x,w)), sum(a*a*b for a,b in zip(x,w))
        return [u-2*q*t+s*q*q for q in qs]
    if i in (8,9):
        sx, sy = map(sum, zip(*x))
        if i == 9:
            return [sx*a+sy*b for a,b in qs]
        ss = sum(a*a+b*b for a,b in x)
        return [ss-2*(sx*a+sy*b)+n*(a*a+b*b) for a,b in qs]
    if i == 10:
        return sum((2*j+1-n)*v for j,v in enumerate(sorted(x)))
    if i == 11:
        # An order-statistic tree over compressed ranks.
        ranks = {v:j+1 for j,v in enumerate(sorted(set(x)))}
        tree = [0]*(len(ranks)+1)
        count = 0
        for j,v in enumerate(x):
            count += j
            k = ranks[v]
            while k:
                count -= tree[k]
                k &= k-1
            k = ranks[v]
            while k < len(tree):
                tree[k] += 1
                k += k & -k
        return count
    if i == 12:
        starts, ends = map(sorted,zip(*x))
        return [bisect_right(starts,b)-bisect_left(ends,a) for a,b in qs]
    if i == 13:
        starts, sw, *_ = prefix((a,w) for a,b,w in x)
        ends, ew, *_ = prefix((b,w) for a,b,w in x)
        return [sw[bisect_right(starts,b)]-ew[bisect_left(ends,a)] for a,b in qs]
    if i == 14:
        d = defaultdict(lambda: [0, 0, 0])
        for k,v in x:
            row = d[k]
            row[0] += 1
            row[1] += v
            row[2] += v*v
        return [d[k][2]-2*q*d[k][1]+q*q*d[k][0] for k,q in qs]
    if i >= 15:
        keys = set(x)
        return sum(q in keys for q in qs) if i == 15 else sum(q not in keys for q in qs)
    keys, mass, s, ss = prefix(x if i == 7 else zip(x, [1]*n))
    out = []
    for q in qs:
        k = bisect_right(keys,q)
        if i in (0,7):
            value = q*(2*mass[k]-mass[-1])+s[-1]-2*s[k]
        elif i == 1:
            value = ss[-1]-ss[k]-2*q*(s[-1]-s[k])+q*q*(n-k)
        elif i == 2:
            value = s[k]+q*(n-k)
        elif i == 3:
            a, b = bisect_right(keys,q-3), bisect_right(keys,q+7)
            value = -3*a+s[b]-s[a]-q*(b-a)+7*(n-b)
        elif i == 4:
            value = ss[k]+q*(n-k)
        else:
            value = ss[bisect_left(keys,q)]
        out.append(value)
    return out


def zig_reference():
    import ctypes as c
    call = c.CDLL(os.environ.get("REFERENCE", "/tmp/algebraic.so")).reference
    p = c.POINTER(c.c_int64)
    call.argtypes = (c.c_uint, p, p, c.c_size_t, p, p, c.c_size_t, p)
    call.restype = None

    def prepare(i, columns):
        x, w, q, r = columns
        n, m = len(x), len(q)
        assert max(map(len, columns)) <= 1024 and all(-128 <= v <= 127 for col in columns for v in col)
        a, b, d, e = [(c.c_int64 * len(col))(*col) for col in columns]
        out = (c.c_int64 * m)()

        def run():
            call(i, a, b, n, d, e, m, out)
            return out[0] if i in (10,11,15,16) else out[:]
        return run
    return prepare


def worker(mode):
    t = clock()
    runtime = None
    if mode in ("base", "candidate"):
        import epona
        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        runtime = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    prepare = zig_reference() if mode == "zig" else None
    install = clock()-t
    samples = []
    for i, fn in enumerate(CASES):
        if sys.version_info < (3, 12) and i not in (10, 11):
            continue
        def hits():
            return (epona.hook.code_stats(fn.__code__) or {}).get("hits", 0) if runtime else 0
        for n,m,skew in SIZES:
            cols = inputs(n,m,skew)
            args = arguments(i,*cols)
            call = fn
            if prepare:
                call, args = prepare(i, cols), ()
            elif mode == "manual":
                call, args = manual, (i, *args)
            repeats = 2 if n >= 256 else 25 if n == 64 else 500
            before = hits()
            start = clock()
            result = call(*args)
            first = clock()-start
            mid = hits()
            start = clock()
            for _ in range(repeats):
                final = call(*args)
            warm = (clock()-start)/repeats
            after = hits()
            assert final == result
            samples.append(dict(case=fn.__name__, n=n, m=m, skew=skew, repeats=repeats, first=first,
                                warm=warm, first_hits=mid-before, warm_hits=after-mid,
                                sha256=hashlib.sha256(repr(result).encode()).hexdigest()))
    if runtime:
        runtime.uninstall()
    print(json.dumps(dict(install=install, samples=samples, rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))


def run(blocks):
    rng = random.Random(131)
    os.sched_setaffinity(0, {int(os.environ.get("CPU","0"))})
    modes = ["stock","base","candidate","manual","zig"]
    expected = {}
    dest = HERE.parent / f"results/algebraic/panel-{sys.version_info.minor}.jsonl.gz"
    with gzip.open(dest, "wt") as log:
        for block in range(blocks):
            queue = modes.copy()
            rng.shuffle(queue)
            for mode in queue:
                src = Path(os.environ.get("BASE", "/tmp/af-base"))/"src" if mode == "base" else HERE.parents[2]/"src"
                env = dict(os.environ, PYTHONPATH=str(src), PYTHONHASHSEED="42")
                start = clock()
                raw = subprocess.check_output([sys.executable, HERE, "worker", mode], env=env)
                process = clock()-start
                row = dict(json.loads(raw), process=process, mode=mode, block=block, version=sys.version)
                for j,s in enumerate(row["samples"]):
                    assert expected.setdefault(j,s["sha256"]) == s["sha256"], (mode,s)
                print(json.dumps(row), file=log, flush=True)
                misses = [s["case"] for s in row["samples"] if s["n"] >= 256 and
                          s["first_hits"] + s["warm_hits"] != 1 + s["repeats"]]
                print(block, mode, round(process/1e6,1), misses if mode=="candidate" else "", flush=True)
                if mode == "candidate":
                    assert not misses, misses
                    assert all(not s["first_hits"] and not s["warm_hits"] for s in row["samples"] if s["n"] == 4)


def attribution():
    """Require actual Tier 3 aggregation records and measure early membership exits."""
    import epona
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "0"))})
    cols = inputs(1024, 512, False)
    active = [i for i in range(len(CASES)) if sys.version_info >= (3, 12) or i in (10, 11)]
    checks = [(CASES[i], arguments(i, *cols)) for i in active]
    expected = [fn(*args) for fn, args in checks]
    common = [1]*1024, [1]*512

    def early():
        result = []
        if 15 in active:
            for fn in (semi, anti):
                start = clock()
                for _ in range(100):
                    count = fn(*common)
                result.append((count, (clock()-start)/100))
        return result

    stock = early()
    with epona.install(enable_zig_jit=False, enable_disk_cache=False) as runtime:
        for (fn, args), answer in zip(checks, expected, strict=True):
            assert fn(*args) == answer
            assert epona.hook.code_stats(fn.__code__)["hits"] == 1
        records = [r for r in runtime.stats()["tier3"]["functions"]
                   if any(x.startswith("aggregation:") for x in r["optimizations"])]
        assert {r["qualname"].split(".")[-1] for r in records} == {fn.__name__ for fn, _ in checks}
        candidate = early()
        assert [r[0] for r in candidate] == [r[0] for r in stock]
    print(json.dumps(dict(version=sys.version, records=records, early_stock=stock, early_candidate=candidate)))


def confirm():
    """Recheck the final build against the recorded independent controls."""
    os.sched_setaffinity(0, {int(os.environ.get("CPU","0"))})
    dest = HERE.parent / "results/algebraic"
    minor = sys.version_info.minor
    with gzip.open(dest / f"panel-{minor}.jsonl.gz", "rt") as log:
        runs = list(map(json.loads, log))
    assert len(runs) == 35
    expected = [s["sha256"] for s in runs[0]["samples"]]
    env = dict(os.environ, PYTHONPATH=str(HERE.parents[2]/"src"), PYTHONHASHSEED="42")
    with gzip.open(dest / f"confirm-{minor}.jsonl.gz", "wt") as output:
        for block in range(7):
            start = clock()
            raw = subprocess.check_output([sys.executable, HERE, "worker", "candidate"], env=env)
            elapsed = clock()-start
            row = dict(json.loads(raw), process=elapsed, mode="candidate", block=block, version=sys.version)
            print(json.dumps(row), file=output)
            runs.append(row)
    for row in runs:
        assert [s["sha256"] for s in row["samples"]] == expected
        if row["mode"] == "candidate":
            for s in row["samples"]:
                if s["n"] >= 256:
                    assert s["first_hits"] == 1 and s["warm_hits"] == s["repeats"], s
                if s["n"] == 4:
                    assert s["first_hits"] == s["warm_hits"] == 0, s


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        worker(sys.argv[2])
    elif sys.argv[1] == "attribution":
        attribution()
    elif sys.argv[1] == "confirm":
        confirm()
    else:
        run(int(sys.argv[1]))
