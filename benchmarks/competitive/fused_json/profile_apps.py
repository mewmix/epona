import cProfile
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import traceback

from apps import case, NAMES


def profile(name):
    try:
        fn = case(name)
        p = cProfile.Profile(time.process_time)
        result = p.runcall(fn)
        rows = sorted((s for s in p.getstats() if hasattr(s.code,"co_filename")),key=lambda s:-s.inlinetime)
        times = [(s.code.co_filename.split("site-packages/")[-1],s.code.co_qualname,s.callcount,
                  s.inlinetime,s.totaltime) for s in rows if s.code is json.loads.__code__ or s in rows[:8]]
        return dict(case=name,profile=times,output=type(result).__name__)
    except Exception:
        return dict(case=name,error=traceback.format_exc()[-1100:])


if __name__ == "__main__":
    if len(sys.argv)>1:
        print(json.dumps(profile(sys.argv[1])))
    else:
        path = Path(__file__).resolve().parents[1]/"results/fused-json/app-profiles.jsonl.gz"
        with gzip.open(path,"wt") as out:
            for n in (*NAMES,"vllm"):
                py = Path(os.environ["W"])/("ape" if n in ("ape","web3") else "c12")/"bin/python"
                env = dict(os.environ,LITELLM_LOCAL_MODEL_COST_MAP="True",HF_HUB_OFFLINE="1",
                           OPENBLAS_NUM_THREADS="1",HOME="/tmp/fj-home")
                p = subprocess.run([py,__file__,n],capture_output=True,env=env,timeout=45)
                row = json.loads(p.stdout.splitlines()[-1])
                print(n,row.get("error","")[-150:],flush=True)
                print(json.dumps(row),file=out)
