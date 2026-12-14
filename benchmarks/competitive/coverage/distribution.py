"""Same function, different costs. One real invocation per recorded result."""
import json
import statistics
import sys
import time

import epona


class Base:
    def charge(self):
        return self.value + self.value // 8


class Item(Base):
    def __init__(self, value):
        self.value = value


class Computed(Base):
    @property
    def value(self):
        return 1


def total(items):
    amount = 0
    for item in items:
        amount += item.charge()
    return amount


def fields(items):
    amount = 0
    for item in items:
        amount += item.value
    return amount


def run():
    global operation
    operation = fields if "--fields" in sys.argv else total
    slow = [Computed() for _ in range(512)]
    fast = [Item(1) for _ in range(128)]
    blocks = [slow, fast, slow, fast]

    def nested(items):
        start = time.process_time_ns()
        for _ in range(512):
            assert operation(items) == len(items)
        return (time.process_time_ns() - start) / 512

    def sample(items):
        start = time.process_time_ns()
        # Keep the driver in CPython so code_stats sees top-level dispatch.
        try:
            for _ in range(512):
                assert operation(items) == len(items)
        finally:
            elapsed = time.process_time_ns() - start
        return elapsed / 512

    if "--nested" in sys.argv:
        sample = nested
    stock = [statistics.median(sample(items) for _ in range(5)) for items in blocks]
    results = []
    with epona.install(enable_tier1=False, enable_object_vm=True, enable_zig_jit=False,
                       hot_threshold=2, loop_threshold=2, telemetry_level=1) as runtime:
        for items, ref in zip(blocks, stock):
            before = (epona.hook.code_stats(operation.__code__) or {}).get("hits", 0)
            timing = [sample(items) for _ in range(5)]
            hits = epona.hook.code_stats(operation.__code__)["hits"] - before
            results.append(dict(shape=type(items[0]).__name__, calls=2560, stock_ns=ref,
                                ns=timing, ratio=ref/statistics.median(timing), hits=hits))
        print(json.dumps(dict(blocks=results, triggers=runtime.stats()["tier3"]["compile_triggers"])))
        if "--nested" in sys.argv:
            return  # Direct C-to-C calls do not increment the callee's code_stats.
        assert all(row["hits"] for row in results)
        assert all(row["hits"] < row["calls"] // 10 for row in results[::2])


if __name__ == "__main__":
    run()
