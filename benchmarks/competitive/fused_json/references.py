"""Standalone references, excludes file IO/printing from inner measurements."""
import json
import os
import random
import subprocess
import tempfile
from time import perf_counter_ns

from campaign import fixture, OUT

os.sched_setaffinity(0, {int(os.getenv("CPU","0"))})
rng = random.Random(97)
fn, args, *_ = fixture("distances","stock")
expected = fn(*args)
with tempfile.NamedTemporaryFile() as data, (OUT/"references.jsonl").open("w") as output:
    data.write(args[0].encode())
    data.flush()
    for block in range(7):
        for mode in rng.sample(["zig","cpp"],2):
            start = perf_counter_ns()
            stdout = subprocess.check_output(["/tmp/fj-dist-"+mode,data.name])
            elapsed = perf_counter_ns()-start
            r = json.loads(stdout)
            assert r.pop("output") == expected
            print(json.dumps(dict(r,block=block,process_ns=elapsed,mode=mode)),file=output)
