"""Compare whole native columns with cache-sized chunks at fixed output sizes."""
import json
import random
from time import perf_counter_ns
from epona.native_loader import core, hook
from epona.tier2.descriptors import _json_projection

provider = hook._json_provider()
schema = _json_projection(("value",))
rng = random.Random(41)
queries = list(range(-64,64))
for n in (511,512,513,4096,65536):
    values = [rng.randrange(-2**63,2**63) for _ in range(n)]
    data = json.dumps([{"value":v} for v in values])
    expected = [sum((v-q)**2 for v in values) for q in queries]
    for block in range(7):
        modes = [True,False]
        rng.shuffle(modes)
        for streaming in modes:
            before = hook._json_stats()["projected"]
            start = perf_counter_ns()
            for _ in range(10):
                output = core._aggregate_region(provider,(data,schema,streaming),queries,
                                                8,0,(0,0,0,1,-2,1))
            elapsed = perf_counter_ns()-start
            assert expected==output and hook._json_stats()["projected"]-before==10
            print(json.dumps(dict(n=n,block=block,streaming=streaming,ns=elapsed/10,hits=10)))
