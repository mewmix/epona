"""Measure import and install separately in randomized, fresh CPython processes."""
import json
import random
import statistics
import subprocess
import sys

WORKER = """
import resource, sys, time
t0 = time.perf_counter_ns()
import zigaccel
t1 = time.perf_counter_ns()
mode = sys.argv[1]
zigaccel.install(enable_tier1='1' in mode, enable_tier2='2' in mode,
                 enable_tier3='3' in mode)
t2 = time.perf_counter_ns()
print((t1-t0)/1e6, (t2-t1)/1e6, resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
"""


def main():
    modes = ["off", "1", "2", "3", "123"] * 9
    random.Random(73).shuffle(modes)
    rows = {}
    for mode in modes:
        values = subprocess.check_output([sys.executable, "-c", WORKER, mode], text=True)
        rows.setdefault(mode, []).append(list(map(float, values.split())))
    print(json.dumps({
        "columns": ["import_ms", "install_ms", "process_peak_rss_linux_kib"],
        "samples": rows,
        "median_total_ms": {k: statistics.median(i + j for i, j, _ in v)
                            for k, v in rows.items()},
    }, indent=2))


if __name__ == "__main__":
    main()
