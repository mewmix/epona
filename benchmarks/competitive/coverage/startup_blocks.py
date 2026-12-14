"""Separate import, activation, first specialization and steady use in clean workers."""
import gzip
import json
import os
import random
import subprocess
import sys
import time
from pathlib import Path

WORKER = """
import sys, time
mode, case = sys.argv[1:]
clock = time.perf_counter_ns
data = {}
def timed(name, fn):
    start = clock()
    result = fn()
    data[name] = clock() - start
    return result

def libraries():
    import dataclasses, csv, statistics
    return statistics.variance([1., 2., 3.])

def cost(x):
    total = 0
    for i in range(x):
        total += i
    return total

if case == 'before':
    assert timed('before', libraries) == 1
if mode != 'stock':
    start = clock()
    import epona
    data['import'] = clock() - start
    flags = dict(enable_disk_cache=False, enable_zig_jit=False)
    if mode in ('lazy', 'eager'):
        flags.update(lazy_initialization=mode == 'lazy', enable_library_pipelines=True)
    def activate():
        return epona.install(**flags)
    rt = timed('install', activate)
if case == 'after':
    assert timed('after', libraries) == 1
if case == 'access' and mode != 'stock':
    timed('explicit', lambda: (rt.tier1, rt.tier3))
if case in ('short', 'long'):
    assert timed('first', lambda: cost(2000)) == 1999000
    if mode != 'stock':
        for index in range(1, 33):
            stats = epona.hook.code_stats(cost.__code__) or {}
            if stats.get('hits', 0):
                data['first_hit_index'] = index
                data['first_hit_call'] = data.get('probe', data['first'])
                break
            assert timed('probe', lambda: cost(2000)) == 1999000
        assert 'first_hit_index' in data
    if case == 'long':
        assert timed('long', lambda: sum(cost(2000) for _ in range(10000))) == 19990000000
if mode != 'stock':
    timed('uninstall', epona.uninstall)
    if case == 'cycles':
        start = clock()
        for _ in range(20):
            activate()
            epona.uninstall()
        data['cycle'] = (clock() - start) / 20
    assert not epona.hook.get_stats()['enabled']
print(data)
"""


def main():
    import ast
    rng = random.Random(431)
    cases = ("before", "after", "access", "cycles", "short", "long")
    modes = ("stock", "d0dc945", "off", "lazy", "eager")
    src = Path(__file__).resolve().parents[3] / "src"
    with gzip.open("startup.jsonl.gz", "wt") as out:
        for block in range(7):
            jobs = [(m, c) for m in modes for c in cases]
            rng.shuffle(jobs)
            for mode, case in jobs:
                path = {"stock": "", "d0dc945": "/tmp/d0dc945/src"}.get(mode, str(src))
                env = dict(os.environ, PYTHONPATH=path, PYTHONHASHSEED="0")
                start = time.perf_counter_ns()
                result = subprocess.check_output([sys.executable, "-c", WORKER, mode, case], env=env)
                elapsed = time.perf_counter_ns() - start
                row = dict(ast.literal_eval(result.decode()), mode=mode, case=case,
                           process=elapsed, block=block)
                print(json.dumps(row), file=out, flush=True)
            print(block, flush=True)


if __name__ == "__main__":
    main()
