"""Retry stock compatibility only, keeping definition-specific installs separate."""
import gzip
import json
import os
from pathlib import Path
import tempfile

import official
from check import B,load

os.sched_setaffinity(0,{0})
specs = dict(official.definitions())
with gzip.open(B/"requirements-retry.jsonl.gz","wt") as out:
    for row in load("survey"):
        if "error" not in row:
            continue
        name = row["panel"]
        cohort = row["cohort"]
        folder = specs[name][0]
        if folder=="bm_asyncio_tcp":
            continue
        path = official.W/"extras"/cohort/folder
        if not path.exists():
            continue
        lock = official.F/"locks/extra"/cohort/(folder[3:]+".txt")
        if not lock.exists():
            result = dict(panel=name,cohort=cohort,error=(path/"install.log").read_text()[-800:])
        else:
            with tempfile.TemporaryDirectory(dir=official.W) as tmp:
                result = official.worker(name,specs[name],cohort,"stock",0,Path(tmp),overlay=path)
        print(name,cohort,result.get("error","ok")[-160:],flush=True)
        print(json.dumps(result),file=out,flush=True)
