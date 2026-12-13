"""Use the reference corpus and existing affine worker for guard regression checks."""
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import subprocess
import sys
from time import perf_counter_ns as clock

HERE = Path(__file__).resolve()
C = HERE.parents[1]
sys.path.insert(0,str(C))


def worker(mode):
    from bitset_algebra import overlap, stdlib_inputs
    rows, pairs = stdlib_inputs()
    if mode != "stock":
        import epona
        rt = epona.install(enable_set_algebra=True,enable_zig_jit=False,enable_disk_cache=False)

    def unsupported_format(owner, value):
        return f"{owner}:{value}"

    def unsupported_dict(values, key):
        return values.get(key)

    def unsupported_generator(values):
        return sum(str(x).startswith("2") for x in values)

    results = {}
    for fn,args,reps in ((overlap,(rows,pairs),7), (unsupported_format,("set",11),100000),
                         (unsupported_dict,({"key":11},"key"),100000),
                         (unsupported_generator,(range(12),),10000)):
        def hits():
            return 0 if mode=="stock" else (epona.hook.code_stats(fn.__code__) or {}).get("hits",0)
        for _ in range(12):
            answer = fn(*args)
        before = hits()
        start = clock()
        for _ in range(reps):
            value = fn(*args)
        elapsed = clock()-start
        delta = hits()-before
        assert delta == (reps if mode!="stock" and fn is overlap else 0), (mode,fn,delta)
        assert answer == value
        results[fn.__name__] = dict(wall_ns_per_call=elapsed/reps, native_hits=delta, calls=reps,
                                     checksum=hashlib.sha256(repr(value).encode()).hexdigest())
    if mode != "stock":
        rt.uninstall()
    print(json.dumps(results))


def run():
    rng = random.Random(821)
    checks = {}
    os.sched_setaffinity(0,{int(os.environ.get("CPU",0))})
    with gzip.open(C/f"results/lifting/guards-{sys.version_info.minor}.jsonl.gz","wt") as out:
        for block in range(7):
            order = ["stock","base","candidate"]
            rng.shuffle(order)
            for mode in order:
                root = Path(os.environ.get("BASE","/tmp/sl-base")) if mode=="base" else C.parents[1]
                env = dict(os.environ,PYTHONPATH=str(root/"src"),PYTHONHASHSEED="42")
                def read(*args):
                    return json.loads(subprocess.check_output([sys.executable,*args],env=env))
                samples = read(HERE,mode)
                for name in ("affine","floor"):
                    samples[name] = read(C/"affine_scale.py","--worker",
                                         "stock" if mode=="stock" else "epona-wheel",
                                         "scale-262144","/tmp/sl-cache",name)
                for name,s in samples.items():
                    assert checks.setdefault(name,s["checksum"]) == s["checksum"]
                print(json.dumps(dict(block=block,mode=mode,samples=samples)),file=out,flush=True)


if __name__=="__main__":
    if len(sys.argv)==1:
        run()
    else:
        worker(sys.argv[1])
