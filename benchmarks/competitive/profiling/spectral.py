"""Differentially check upstream helpers whose pyperf driver only returns a duration."""
import hashlib
import json
from pathlib import Path
import runpy
import sys
import engine

mode = sys.argv[1]
runtime, _ = engine.start(mode)
import pyperformance
path = Path(pyperformance.__file__).parent/"data-files/benchmarks/bm_spectral_norm/run_benchmark.py"
module = runpy.run_path(str(path))
out = hashlib.sha256()
for size in (1,7,130,130):
    vector = [1]*size
    for _ in range(20):
        vector = module["eval_AtA_times_u"](vector)
        out.update(repr([x.hex() for x in vector]).encode())
print(json.dumps(dict(mode=mode,version=sys.version,sha256=out.hexdigest(),stats=engine.report(mode,runtime))))
