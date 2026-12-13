"""Stock-only retry for localhost after sandbox bind failures."""
import gzip
import json
from pathlib import Path
import tempfile
from official import B,W,definitions,worker

with gzip.open(B/"socket-retry.jsonl.gz","wt") as out:
    for name in ("asyncio_tcp","asyncio_tcp_ssl"):
        for cohort in ("c12","c14"):
            with tempfile.TemporaryDirectory(dir=W) as path:
                result = worker(name,dict(definitions())[name],cohort,"stock",0,Path(path))
                print(json.dumps(result),file=out,flush=True)
