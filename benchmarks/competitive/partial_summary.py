"""Validate paired worker records and report paired medians with bootstrap intervals."""
from collections import defaultdict
import gzip
import json
import random
from statistics import median
import sys


def summarize(path):
    rng = random.Random(987)
    cases = defaultdict(lambda: defaultdict(dict))
    with (gzip.open if path.endswith(".gz") else open)(path, "rt") as data:
        for line in data:
            row = json.loads(line)
            worker = cases[row["case"]][row["engine"]]
            assert row["block"] not in worker
            worker[row["block"]] = row
    for case, engines in cases.items():
        print(path, case)
        blocks = set(next(iter(engines.values())))
        assert all(set(worker) == blocks for worker in engines.values())
        for block in blocks:
            assert len({(worker[block]["digest"], worker[block]["calls"])
                        for worker in engines.values()}) == 1
        for name, worker in engines.items():
            print(name, len(blocks), "blocks")
            for key in ("first_ns", "admission_ns", "warm_ns", "cpu_ns", "process_ns", "peak_kib"):
                print(key, median(row[key] for row in worker.values()))
            for key in ("transitions", "native_hits", "guard_fails", "early_rejects", "vm_deopts"):
                print(key, sorted({row["counts"].get(key, 0) for row in worker.values()}))
            if name == "on" or "on" not in engines:
                continue
            for key in ("warm_ns", "process_ns", "cpu_ns"):
                ratios = [row[key] / engines["on"][block][key] for block, row in worker.items()]
                samples = sorted(median(rng.choices(ratios, k=len(ratios))) for _ in range(3000))
                print(key, "speedup %.4f [%.3f, %.3f]" % (median(ratios), samples[75], samples[2924]),
                      sum(r > 1 for r in ratios), "wins")


if __name__ == "__main__":
    for path in sys.argv[1:]:
        summarize(path)
