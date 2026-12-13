"""Separate repeated small declines from misses after successful specialization."""
import gzip
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from time import perf_counter_ns

from indexed_aggregation import squared_error


def listed(xs, qs):
    return [sum([(x-q)**2 for x in xs]) for q in qs]


def worker(mode):
    runtime = None
    if mode != "stock":
        import epona
        runtime = epona.install(enable_tier3=mode != "no_hook", enable_zig_jit=False,
                                enable_disk_cache=False)
    measurements = []
    for fn in (squared_error, listed):
        def stats():
            return (epona.hook.code_stats(fn.__code__) or {}) if mode in ("candidate", "base") else {}

        for phase in ("declined", "trained"):
            if phase == "trained":
                assert fn([1]*256, [2]*128) == [256]*128
                if mode in ("candidate", "base"):
                    assert stats().get("hits", 0) == 1
            for m in (0, 1, 3, 8):
                x, q = [0, 1, 2, 3], [2]*m
                for _ in range(100):
                    assert fn(x, q) == [6]*m
                before = stats()
                start = perf_counter_ns()
                for _ in range(10000):
                    result = fn(x, q)
                elapsed = perf_counter_ns()-start
                after = stats()
                assert result == [6]*m and after.get("hits") == before.get("hits")
                measurements.append(dict(case=fn.__name__, phase=phase, m=m, ns=elapsed/10000,
                                         guard_fails=after.get("guard_fails",0)-before.get("guard_fails",0)))
    if runtime:
        runtime.uninstall()
    print(json.dumps(measurements))


def run():
    here = Path(__file__).resolve()
    rng = random.Random(808)
    os.sched_setaffinity(0, {int(os.environ.get("CPU","0"))})
    dest = here.parent / f"results/algebraic/tiny-{sys.version_info.minor}.jsonl.gz"
    with gzip.open(dest, "wt") as log:
        for block in range(7):
            order = ["stock", "no_hook", "base", "candidate"]
            rng.shuffle(order)
            for mode in order:
                src = Path(os.environ.get("BASE", "/tmp/af-base"))/"src" if mode == "base" else here.parents[2]/"src"
                env = dict(os.environ, PYTHONPATH=str(src), PYTHONHASHSEED="42")
                raw = subprocess.check_output([sys.executable, here, mode], env=env)
                print(json.dumps(dict(mode=mode, block=block, samples=json.loads(raw))), file=log)


if __name__ == "__main__":
    if len(sys.argv) == 1:
        run()
    else:
        worker(sys.argv[1])
