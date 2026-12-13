"""Ape script follow-up with individual tiers and a retained Zig cache."""
import gzip
import json
import os
from pathlib import Path
import random
import tempfile

from bench import B, W, execute

os.sched_setaffinity(0,{0})
rng = random.Random(62)
with gzip.open(B/"ape-tiers.jsonl.gz","wt") as output:
    for block in range(7):
        modes = ["stock","import","t1","t2","t3","pre","jit","persistent"]
        rng.shuffle(modes)
        for mode in modes:
            with tempfile.TemporaryDirectory(dir=W) as work:
                row = execute("ape-script","ape",mode,block,Path(work))
            print(json.dumps(row),file=output,flush=True)
            print(block,mode,row["process"],row.get("exit"),flush=True)
