"""Separate parent wall time, unprofiled timing, stock CPU and preparation probes."""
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

HERE = Path(__file__).resolve()
OUT = HERE.parents[1]/"results/lifting"
ROOT = HERE.parents[3]
clock = time.perf_counter_ns


def case(name):
    sys.path.extend(("/tmp/sl-alg", "/tmp/sl-ds", "/tmp/sl-pkgs"))
    x = [i%5 for i in range(4096)]
    if name == "evolution":
        sys.path.append("/tmp/sl-deap")
        from deap import algorithms, base, creator, tools
        from deap.benchmarks import sphere
        creator.create("Minimize", base.Fitness, weights=(-1.0,))
        creator.create("Individual", list, fitness=creator.Minimize)
        toolbox = base.Toolbox()
        toolbox.register("evaluate", sphere)
        toolbox.register("mate", tools.cxTwoPoint)
        toolbox.register("mutate", tools.mutShuffleIndexes, indpb=0.03)
        toolbox.register("select", tools.selTournament, tournsize=3)

        def evolve():
            random.seed(251)
            pop = [creator.Individual(random.choices(range(5),k=1024)) for _ in range(24)]
            final, log = algorithms.eaSimple(pop, toolbox, 0.6, 0.2, 3, verbose=False)
            return [(list(v), v.fitness.values) for v in final], list(log)
        return evolve,(),sphere,(),2
    if name == "sphere":
        from deap.benchmarks import sphere
        return sphere, (x,), sphere, (x,), 128
    if name == "dot":
        from scratch.linear_algebra import dot
        args = x,x[::-1]
        return dot,args,dot,args,128
    if name in ("roots","natural_roots"):
        from sympy import PurePoly, Symbol
        from sympy.polys.rootoftools import ComplexRootOf, _pure_factors
        z = Symbol("z")
        real = ComplexRootOf._get_reals(_pure_factors(PurePoly((z*z-2)**2*(z-1),z)))
        # Stress projection on replicated real isolation rows, not a root-finding benchmark.
        args = (real*512 if name=="roots" else real,)
        fn = ComplexRootOf._count_roots
        return fn,args,fn,args,128
    from machine_learning.dbscan import dbscan,euclidean_distance
    size = 8 if name=="small" else 768
    rng = random.Random(44)
    data = [[(i//3)*8+rng.randint(-1,1) for _ in range(size)] for i in range(60)]
    if name=="floating":
        data = [list(map(float, row)) for row in data]
    return dbscan,(data,2*size**0.5,2),euclidean_distance,(data[0],data[1]),2


def worker(name, mode):
    rt = None
    if mode in ("base","candidate","prepare"):
        import epona
        rt = epona.install(enable_zig_jit=False,enable_disk_cache=False)
    fn,args,target,example,count = case(name)
    code = target.__code__
    if mode == "profile":
        import cProfile
        prof = cProfile.Profile(time.process_time)
        prof.runcall(fn,*args)
        data = prof.getstats()
        own = [s for s in data if s.code is code or any(s.code is c for c in code.co_consts)]
        return dict(self_s=sum(s.inlinetime for s in own), total_s=sum(s.inlinetime for s in data),
                    parent_s=sum(s.inlinetime for s in own if s.code is code),
                    calls=sum(s.callcount for s in own if s.code is code), file=code.co_filename,
                    line=code.co_firstlineno, target=code.co_qualname)
    if mode=="prepare":
        import ctypes as ct
        from epona.tier3.aggregation import match_aggregate
        bound = (target.__self__,)+example if hasattr(target,"__self__") else example
        plan = match_aggregate(code,bound,target.__globals__,target.__builtins__)
        run = ct.PyDLL("/tmp/sl-prepare.so").prepare_only
        run.argtypes = [ct.py_object]*4+[ct.c_int]*2
        params = (epona.hook._aggregate_provider(),example[0],plan.field,
                  example[1] if len(example)>1 else None,plan.flags,100)
        samples = []
        for _ in range(7):
            start = clock()
            assert run(*params)
            samples.append((clock()-start)/100)
        return dict(prepare_ns=samples)
    def stats():
        return (epona.hook.code_stats(code) or {}) if rt else {}
    start = clock()
    answer = fn(*args)
    first = clock()-start
    before = stats()
    start = clock()
    for _ in range(count):
        value = fn(*args)
    warm = (clock()-start)/count
    after = stats()
    assert answer == value and type(answer) is type(value)
    matches = [r for r in rt.stats()["tier3"]["functions"]
               if r["qualname"].endswith("."+code.co_qualname)] if rt else []
    return dict(first_ns=first, warm_ns=warm, count=count, first_hits=before.get("hits",0),
                warm_hits=after.get("hits",0)-before.get("hits",0), records=matches,
                rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                digest=hashlib.sha256(repr(answer).encode()).hexdigest())


def run(negative=False):
    os.sched_setaffinity(0,{int(os.environ.get("CPU",0))})
    rng = random.Random(427)
    checks = {}
    names = (("evolution", "natural_roots", "floating") if negative else
             ("dot","sphere","roots","cluster","small"))
    path = "negative" if negative else "upstream"
    with gzip.open(OUT/(path+".jsonl.gz"),"wt") as out:
        for block in range(-1,7):
            jobs = [(n,m) for n in names
                    for m in (("profile","prepare") if block<0 else ("stock","base","candidate"))
                    if not (m=="prepare" and (negative or n=="small"))]
            rng.shuffle(jobs)
            for name,mode in jobs:
                src = Path(os.environ.get("BASE","/tmp/sl-base"))/"src" if mode=="base" else ROOT/"src"
                env = dict(os.environ,PYTHONPATH=str(src),OPENBLAS_NUM_THREADS="1",PYTHONHASHSEED="42")
                start = clock()
                raw = subprocess.check_output([sys.executable,HERE,name,mode],env=env)
                process = clock()-start
                row = dict(json.loads(raw),name=name,mode=mode,process_ns=process,block=block)
                if block>=0:
                    assert checks.setdefault(name,row["digest"]) == row["digest"]
                print(json.dumps(row),file=out,flush=True)
                print(block,name,mode,round(process/1e6,2),row.get("warm_hits"),flush=True)


if __name__=="__main__":
    if len(sys.argv)==3:
        print(json.dumps(worker(*sys.argv[1:])))
    else:
        run("negative" in sys.argv)
