"""Time an unmodified helper inside a numeric loop and verify native coverage."""
import json
import statistics
import tempfile
import time
from pathlib import Path

import zigaccel


def price(value):
    return value * 3 + 1


def total(n):
    result = 0
    for i in range(n):
        result += price(i)
    return result


def samples():
    times = []
    for _ in range(11):
        start = time.perf_counter_ns()
        value = total(100_000)
        times.append((time.perf_counter_ns() - start) / 1e6)
        assert value == 3 * 99999 * 100000 // 2 + 100000
    return times


if __name__ == "__main__":
    stock = samples()
    with tempfile.TemporaryDirectory() as directory:
        with zigaccel.install(loop_threshold=1, cache_dir=Path(directory)) as rt:
            start = time.perf_counter_ns()
            total(100_000)
            cold = (time.perf_counter_ns() - start) / 1e6
            native = samples()
            hits = zigaccel.hook.code_stats(total.__code__)["hits"]
    print(json.dumps(dict(stock_ms=stock, active_ms=native, cold_ms=cold, native_hits=hits,
                          median_speedup=statistics.median(stock)/statistics.median(native)), indent=2))
