"""Paired fresh-process qualification. Run with assertions enabled."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import time
from types import FunctionType, SimpleNamespace

from apps import NAMES, case, public

HERE = Path(__file__).resolve()
OUT = HERE.parents[1]/"results/fused-json"
ROOT = HERE.parents[3]
MATH = ("total","squared_total","filtered_total","grouped_total","distances")
PLAIN = ("twitter","citm_catalog","canada","tiny","hooks","malformed")
clock = time.perf_counter_ns


def fixture(name, engine):
    if name in NAMES:
        return case(name), (), 3, 0
    import regions
    loads = json.loads
    if engine=="fast":
        import fastsimdjson
        loads = fastsimdjson.loads
    if engine=="orjson":
        import orjson
        loads = orjson.loads
    if engine=="msgspec":
        import msgspec
        loads = msgspec.json.Decoder().decode
    if engine=="pysimdjson":
        import simdjson
        parser = simdjson.Parser()
        loads = lambda s: parser.parse(s, recursive=True)
    if name in PLAIN:
        if name in ("tiny","hooks","malformed"):
            doc = '{"amount":12,"active":true}'
            if name=="hooks":
                return lambda: json.loads(doc,parse_int=str),(),10000,len(doc)
            if name=="malformed":
                def malformed():
                    try:
                        json.loads(doc[:-1])
                    except json.JSONDecodeError as e:
                        return e.msg,e.pos
                    raise AssertionError
                return malformed,(),5000,len(doc)
            return loads,(doc,),10000,len(doc)
        doc = public(name)
        return loads,(doc,),5,len(doc.encode())
    fn = getattr(regions,name)
    if loads is not json.loads:
        fn = FunctionType(fn.__code__,dict(vars(regions),json=SimpleNamespace(loads=loads)))
    n = 4096
    doc = json.dumps([dict(value=i-2000,amount=i-2000,category=str(i%17),active=bool(i%3)) for i in range(n)])
    probes = [str(i%19) if name=="grouped_total" else i-64 for i in range(128)]
    return fn, (doc,probes) if fn.__code__.co_argcount==2 else (doc,), 4,len(doc)


def worker(name,mode):
    start = clock()
    rt = None
    if mode in ("wheel","base","decode","fused","fused14","off"):
        import epona
        rt = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    if mode=="cinder":
        import cinderx
        import cinderx.jit
        cinderx.init()
        cinderx.jit.auto()
        assert cinderx.jit.is_enabled()
    install = clock()-start
    fn,args,count,size = fixture(name,mode)
    def stats():
        if rt and hasattr(epona.hook,"_json_stats"):
            return epona.hook._json_stats()
        return {}
    before = stats()
    cpu = time.process_time_ns()
    t0 = clock()
    output = fn(*args)
    first = clock()-t0
    t = clock()
    for _ in range(count):
        result = fn(*args)
    warm = (clock()-t)/count
    elapsed = time.process_time_ns()-cpu
    after = stats()
    assert output == result
    encoded = repr(output).encode("utf8","surrogatepass")
    hits = {}
    if rt and name in MATH:
        hits = epona.hook.code_stats(fn.__code__) or {}
    info = dict(first_ns=first,warm_ns=warm,install_ns=install,calls=count+1,cpu_ns=elapsed,
                size=size,digest=hashlib.sha256(encoded).hexdigest(),hits=hits.get("hits",0),
                guards=hits.get("guard_fails",0),rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                native={k:v-before[k] for k,v in after.items()},python=sys.version.split()[0])
    if mode=="cinder":
        info["compiled"] = cinderx.jit.is_jit_compiled(fn)
    if rt:
        rt.uninstall()
    return info


def run(panel):
    os.sched_setaffinity(0,{int(os.getenv("CPU","0"))})
    rng = random.Random(904)
    names = ("dspy","sglang") if panel=="retry" else NAMES if panel=="apps" else MATH if panel=="math" else PLAIN
    if panel == "ablation":
        names = ("requests-load","web3","ape","dspy","sglang","pyperf-load","schema","dbscan")
    jobs = []
    for name in names:
        modes = ["stock","wheel","base","decode","fused"]
        if panel == "ablation":
            modes = ["off","fused"]
        elif panel in ("apps","retry"):
            modes = ["stock","fused"]
        elif name not in ("tiny","hooks","malformed"):
            modes += ["fast","orjson","msgspec","pysimdjson"]
            if panel=="math":
                modes += ["stock14","fused14","cinder","pypy"]
        jobs.extend((name,m) for m in modes)
    with gzip.open(OUT/(panel+".jsonl.gz"),"wt") as log:
        for block in range(7):
            rng.shuffle(jobs)
            for name,mode in jobs:
                envdir = ("ape" if name in ("web3","ape") else "pp" if mode=="pypy" else
                          "c14" if mode in ("stock14","fused14","cinder") else "c12")
                py = Path(os.environ["W"])/envdir/"bin/python"
                src = {"wheel":"/tmp/fj-wheel","base":"/tmp/fj-base/src"}.get(mode,str(ROOT/"src"))
                env = dict(os.environ,PYTHONPATH=src+":/tmp/fj-comp",PYTHONHASHSEED="42",
                           EPONA_SIMD_JSON={"decode":"decode","fused":"1","fused14":"1"}.get(mode,""),
                           LITELLM_LOCAL_MODEL_COST_MAP="True",HF_HUB_OFFLINE="1",HOME="/tmp/fj-home",
                           OPENBLAS_NUM_THREADS="1",OMP_NUM_THREADS="1")
                start = clock()
                p = subprocess.run([py,HERE,name,mode],env=env,capture_output=True,timeout=60)
                process = clock()-start
                r = json.loads(p.stdout.splitlines()[-1]) if not p.returncode else dict(
                    error=p.stderr.decode(errors="replace")[-650:])
                row = dict(r,case=name,mode=mode,block=block,process_ns=process)
                print(json.dumps(row),file=log,flush=True)
                print(block,name,mode,r.get("native",{}),r.get("error","")[-150:],flush=True)


if __name__=="__main__":
    if len(sys.argv)==3:
        print(json.dumps(worker(*sys.argv[1:])))
    else:
        run(sys.argv[1])
