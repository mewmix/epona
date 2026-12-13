"""PyMem object-domain requests, on a single GIL thread without tracing."""
import gc
import json
import os
import subprocess
import sys

import alloc_probe
from campaign import MATH, OUT, fixture


def sample(name, mode):
    if mode in ("decode","fused"):
        import epona
        rt = epona.install(enable_zig_jit=False,enable_disk_cache=False)
    else:
        rt = None
    fn,args,*_ = fixture(name,mode)
    expected = fn(*args)
    gc.collect()
    before = epona.hook._json_stats() if rt else {}
    actual,count,size = alloc_probe.measure(fn,args)
    after = epona.hook._json_stats() if rt else {}
    assert actual == expected
    if rt:
        rt.uninstall()
    diff = {k:after[k]-v for k,v in before.items()}
    if mode=="fused":
        assert diff["projected"]==1 and diff["materialized"]==0
    return dict(case=name,mode=mode,events=count,bytes=size,native=diff)


if __name__ == "__main__":
    if len(sys.argv)>1:
        print(json.dumps(sample(*sys.argv[1:])))
    else:
        with (OUT/"objects.jsonl").open("w") as log:
            for name in MATH:
                for mode in ("stock","fast","decode","fused"):
                    env = dict(os.environ,EPONA_SIMD_JSON={"decode":"decode","fused":"1"}.get(mode,""))
                    print(subprocess.check_output([sys.executable,__file__,name,mode],env=env,text=True).strip(),
                          file=log,flush=True)
