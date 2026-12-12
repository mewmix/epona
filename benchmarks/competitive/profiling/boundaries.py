"""Diagnostic inclusive wall at native try_* calls, including declined calls."""
from collections import Counter
import json
import os
from pathlib import Path
import sys
from time import perf_counter_ns

import bench
import engine
from epona.native_loader import core, GUARD_FALLBACK

durations = Counter()
calls = Counter()


def instrument(name, fn):
    def timed(*args, **kwargs):
        t = perf_counter_ns()
        result = fn(*args, **kwargs)
        delta = perf_counter_ns()-t
        label = name + (".decline" if result is GUARD_FALLBACK else ".return")
        durations[label] += delta
        calls[label] += 1
        return result
    return timed


for symbol in dir(core):
    if symbol.startswith("try_"):
        setattr(core,symbol,instrument(symbol,getattr(core,symbol)))

runtime, bootstrap = engine.start("pre")
t = perf_counter_ns()
from lifecycle import launch
phases = launch("script")
elapsed = perf_counter_ns()-t
rows = [dict(case="script",ns=elapsed,boundary_ns=dict(durations),calls=dict(calls),
             phases=phases,stats=engine.report("pre",runtime),
             state=json.loads(Path(os.environ["FRONTIER_RESULT"]).read_text())["canonical"])]
for name,n in bench.cases("crypto").items():
    fn,args = bench.setup(name)
    durations.clear()
    calls.clear()
    t = perf_counter_ns()
    for _ in range(n):
        result = fn(*args)
    rows.append(dict(case=name,ns=perf_counter_ns()-t,boundary_ns=dict(durations),
                     calls=dict(calls),digest=bench.digest(result)))
Path(sys.argv[1]).write_text(json.dumps(rows,indent=2)+"\n")
