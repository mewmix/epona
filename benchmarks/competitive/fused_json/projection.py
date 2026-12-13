"""Private preparation control, separate from automatic recognition."""
import json
import random
from time import perf_counter_ns
import epona
from epona.native_loader import hook, core
from epona.tier2.descriptors import _json_projection

provider = hook._json_provider()
schema = _json_projection(("point","x"))
text = json.dumps([{"point":{"x":i-2048},"tags":["a","b"]} for i in range(4096)])
expected = sum((i-2048)**2 for i in range(4096))


def project():
    return core._aggregate_region(provider,(text,schema),(),8,4,(0,0,0,1,0,0))


def materialize():
    return sum(r["point"]["x"]**2 for r in json.loads(text))


if __name__ == "__main__":
    rng = random.Random(392)
    samples = []
    with epona.install(enable_zig_jit=False,enable_tier3=False):
        for _ in range(7):
            jobs = [project,materialize]
            rng.shuffle(jobs)
            for job in jobs:
                before = hook._json_stats()
                start = perf_counter_ns()
                for _ in range(10):
                    result = job()
                elapsed = perf_counter_ns()-start
                after = hook._json_stats()
                key = "materialized" if job is materialize else "projected"
                assert result == expected and after[key]-before[key] == 10
                samples.append(dict(job=key,ns=elapsed/10,hits=10))
    print(json.dumps(samples))
