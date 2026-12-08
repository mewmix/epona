"""First native call in twelve fresh runtimes sharing one private cache."""
import json
import statistics
import tempfile
import time
from pathlib import Path

import zigaccel


def loop(n):
    s = 0
    for i in range(n):
        s += i
    return s


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as directory:
        times = []
        for _ in range(12):
            with zigaccel.install(loop_threshold=1, cache_dir=Path(directory)):
                start = time.perf_counter_ns()
                assert loop(100) == 4950
                times.append((time.perf_counter_ns() - start) / 1e6)
                assert zigaccel.hook.code_stats(loop.__code__)["hits"] > 0
    print(json.dumps(dict(cold_ms=times[0], warm_ms=times[1:],
                          median_warm_ms=statistics.median(times[1:])), indent=2))
