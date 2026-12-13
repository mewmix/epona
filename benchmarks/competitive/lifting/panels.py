"""Replay the existing independent and Ape panels using this build."""
import gzip
import json
import os
from pathlib import Path
import random
import sys
import tempfile

HERE = Path(__file__).resolve()
F = Path(os.environ.get("FRONTIER", "/tmp/af-frontier"))/"benchmarks/competitive/frontier"
sys.path.insert(0, str(F))
import bench
import official
from check import verify_ape

OUT = HERE.parents[1]/"results/lifting"
W = bench.W
SRC = HERE.parents[3]/"src"
ADDITIONAL = ("base64 gc_traversal go hexiom pathlib regex_compile regex_dna regex_v8 "
              "spectral_norm sqlalchemy_declarative xml_etree").split()
APE = ["ape-"+n for n in ("help", "compile", "cached", "collect", "test", "foundry", "script")]


def run(panel):
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "0"))})
    os.environ.update(HOME=str(W/"home"), PATH=str(W/"bin")+":"+os.environ["PATH"],
                      OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1")
    rng = random.Random(409)
    specs = dict(official.definitions())
    names = official.PRIOR + official.EXTENDED + ADDITIONAL
    rows = []
    with tempfile.TemporaryDirectory() as directory, gzip.open(OUT/(panel+".jsonl.gz"),"wt") as out:
        # Preserve the upstream harness and its relative bootstrap paths.
        root = Path(directory)
        for name in ("ape", "compiled", "fixture"):
            (root/name).symlink_to(W/name)
        (root/"c12-src").symlink_to(SRC)
        bench.W = root
        for block in range(7):
            queue = ([(n,"ape",m) for n in APE for m in ("stock","pre")] if panel=="ape" else
                     [(n,c,m) for n in names for c in ("c12","c14") for m in ("stock","pre")])
            rng.shuffle(queue)
            for n,c,m in queue:
                with tempfile.TemporaryDirectory(dir=W) as tmp:
                    if panel == "ape":
                        r = bench.execute(n,c,m,block,Path(tmp))
                    else:
                        r = official.worker(n,specs[n],c,m,block,Path(tmp),overlay=SRC)
                print(json.dumps(r),file=out,flush=True)
                print(block,n,c,m,r.get("exit"),r.get("error",r.get("log",""))[-220:],flush=True)
                rows.append(r)
        if panel == "ape":
            verify_ape(rows)
        else:
            assert all("error" not in r and r["exit"]==0 for r in rows)


if __name__ == "__main__":
    run(sys.argv[1])
