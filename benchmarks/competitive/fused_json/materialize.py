"""Preparation-inclusive Path A sanity check on the pinned corpora."""
import json
from pathlib import Path
import sys
import time
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"json_feasibility"))
from workloads import public
import epona


def measure():
    data = {k: public(k) for k in ("twitter","canada","citm_catalog")}
    result = {}
    for mode in ("stock","decode"):
        runtime = epona.install(enable_zig_jit=False) if mode=="decode" else None
        result[mode] = {}
        for name,doc in data.items():
            before = epona.hook._json_stats()
            start = time.process_time_ns()
            for _ in range(10):
                value = json.loads(doc)
            elapsed = time.process_time_ns()-start
            hits = epona.hook._json_stats()["materialized"] - before["materialized"]
            assert hits == (10 if runtime else 0)
            result[mode][name] = dict(hits=hits, ns=elapsed/10, size=len(value))
        if runtime:
            runtime.uninstall()
    return result


if __name__ == "__main__":
    print(json.dumps(measure()))
