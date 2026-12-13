"""End-to-end preparation-inclusive medians for the same original sum."""
import json
from pathlib import Path
import random
import statistics
import struct
import time

import epona


def squared(xs):
    return sum(x*x for x in xs)


def weighted(xs):
    return sum(i*x for i,x in enumerate(xs))


def projected(xs, qs):
    return [sum((row["value"]-q)**2 for row in xs) for q in qs]


def run():
    n = 16384
    items = list(range(n))
    mapping = dict(enumerate(items))
    cases = dict(values=(squared, (mapping.values(),)), keys=(squared,(mapping.keys(),)),
                 sequence=(squared,(items,)), ranges=(squared,(range(n),)),
                 contiguous=(squared,(memoryview(struct.pack(f"{n}q",*items)).cast("q"),)),
                 positions=(weighted,(items,)),
                 records=(projected,([{"value":v,"tag":None} for v in items[:2048]],items[:128])))
    rng = random.Random(74)
    results = []
    reference = {}
    for block in range(7):
        order = ["stock","candidate"]
        rng.shuffle(order)
        for mode in order:
            runtime = epona.install(enable_zig_jit=False) if mode=="candidate" else None
            for name,(fn,args) in cases.items():
                answer = fn(*args)
                assert reference.setdefault(name,answer) == answer

                def hits():
                    return (epona.hook.code_stats(fn.__code__) or {}).get("hits",0) if runtime else 0

                before = hits()
                start = time.perf_counter_ns()
                for _ in range(8):
                    result = fn(*args)
                elapsed = (time.perf_counter_ns()-start)/8
                assert result == answer
                count = hits()-before
                assert count == (8 if runtime else 0), (name,count)
                results.append(dict(mode=mode, case=name, block=block, hits=count, ns=elapsed))
            if runtime:
                runtime.uninstall()
    for name in cases:
        print(name,[round(statistics.median(r["ns"] for r in results if r["mode"]==m and r["case"]==name))
                    for m in ("stock","candidate")])
    out = Path(__file__).resolve().parents[1]/"results/lifting/domains.json"
    out.write_text(json.dumps(results)+"\n")


if __name__ == "__main__":
    run()
