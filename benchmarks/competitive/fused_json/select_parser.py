"""Parser-only and materialization contracts are separate."""
import gzip
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "json_feasibility"))
from workloads import public


def worker(name, engine):
    if engine == "stock":
        fn = json.loads
    elif engine == "fastsimdjson":
        import fastsimdjson
        fn = fastsimdjson.loads
    elif engine == "pysimdjson":
        import simdjson
        parser = simdjson.Parser()
        fn = lambda s: parser.parse(s, recursive=True)
    data = public(name)
    start = time.perf_counter_ns()
    for _ in range(20):
        result = fn(data)
    elapsed = time.perf_counter_ns()-start
    assert result == json.loads(data)
    print(json.dumps(dict(ns=elapsed/20)))


def run():
    os.sched_setaffinity(0,{0})
    rng = random.Random(313)
    jobs = [(name,mode) for name in ("twitter","canada","citm_catalog")
            for mode in ("parse","std","zimd","fastsimdjson","pysimdjson","stock")]
    out = Path(__file__).resolve().parents[1] / "results/fused-json/selection.jsonl.gz"
    with gzip.open(out,"wt") as f:
        for block in range(7):
            rng.shuffle(jobs)
            for name,mode in jobs:
                path = Path(os.environ["EPONA_JSON_CORPORA"])/(name+".json")
                args = [sys.executable,__file__,name,mode]
                if mode in ("parse","std","zimd"):
                    args = ["/tmp/fj-"+mode, *(["decode","20"] if mode=="std" else []),path]
                proc = subprocess.run(args, capture_output=True)
                row = json.loads(proc.stdout) if not proc.returncode else dict(error=proc.stderr.decode()[:500])
                if "wall_ns" in row:
                    row["ns"] = row["wall_ns"]/20
                print(json.dumps(dict(row,block=block,case=name,engine=mode,exit=proc.returncode)),file=f,flush=True)


if __name__ == "__main__":
    if len(sys.argv)>1:
        worker(*sys.argv[1:])
    else:
        run()
