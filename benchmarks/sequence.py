"""Measure early exits separated from compilation and data construction."""
import json
import tempfile
import time
from pathlib import Path

import zigaccel


def first_negative(xs):
    for x in xs:
        if x < 0:
            return x
    return 0


if __name__ == "__main__":
    xs = [-1] + [2] * 100_000
    with tempfile.TemporaryDirectory() as directory:
        with zigaccel.install(cache_dir=Path(directory), loop_threshold=1):
            assert first_negative(xs) == -1
            samples = []
            for _ in range(11):
                start = time.perf_counter_ns()
                for _ in range(100):
                    assert first_negative(xs) == -1
                samples.append((time.perf_counter_ns() - start) / 100)
            hits = zigaccel.hook.code_stats(first_negative.__code__)["hits"]
    print(json.dumps(dict(ns_per_call=samples, native_hits=hits), indent=2))
