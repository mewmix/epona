"""Join a stock CPU profile to a separate unprofiled replay using exact code objects."""
from collections import Counter
import cProfile
import dis
import gzip
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import types

from bench import B, F, W, cases, digest, setup
import engine


def classify(code, entry):
    if not isinstance(code, types.CodeType):
        return "native extension or built-in"
    if code.co_flags & 0x380:
        return "async"
    if code.co_flags & 32:
        return "generator"
    if entry.reccallcount:
        return "recursive"
    ops = Counter(i.opname for i in dis.get_instructions(code))
    names = set(code.co_names)
    if names & {"read","recv","write","sendall","poll","select"}:
        return "I/O"
    if names & {"encode","decode","loads","dumps","serialize"}:
        return "serialization"
    if names & {"split","join","search","match","strip","lower","replace","startswith"}:
        return "string"
    if names & {"keys","items","values","get","setdefault"} or ops["BUILD_MAP"]:
        return "dictionary"
    if ops["CHECK_EXC_MATCH"]:
        return "exception handling"
    if ops["FOR_ITER"]:
        return "container traversal"
    if ops["LOAD_ATTR"]:
        return "method" if ops["CALL"] else "attribute"
    if ops["BINARY_OP"]:
        return "numeric"
    return "dynamic calls" if ops["CALL"] else "other"


def run(fn, args, n):
    for _ in range(n):
        result = fn(*args)
    return result


def scenario():
    import ape
    from exercise import exercise
    with ape.networks.parse_network_choice("ethereum:local:test"):
        exercise(ape.project, ape.accounts.test_accounts)
    return json.loads(Path(os.environ["FRONTIER_RESULT"]).read_text())["canonical"]


def profile(name, n):
    fn, args = (scenario,()) if name == "scenario" else setup(name)
    expected = digest(fn(*args))
    p = cProfile.Profile(timer=time.process_time)
    observed = p.runcall(run,fn,args,n)
    assert digest(observed) == expected
    entries = sorted(p.getstats(),key=lambda e:-e.inlinetime)
    import epona
    runtime, bootstrap = engine.start("pre",admission_diagnostics=True,measure_native_time=True,telemetry_level=3)
    start = time.perf_counter_ns()
    result = run(fn,args,n)
    elapsed = time.perf_counter_ns()-start
    assert digest(result) == expected
    stats = engine.report("pre",runtime)
    counts, cpu = Counter(), Counter()
    rows = []
    for e in entries:
        code = e.code
        if isinstance(code,types.CodeType):
            state = runtime.tier3.admission(code)
            ns = (epona.hook.code_stats(code) or {}).get("total_native_ns",0)
            line = code.co_firstlineno
            where = code.co_filename
            label = code.co_qualname
        else:
            state = dict(stage="built-in")
            ns, line, where, label = 0,0,"",str(code)
        counts[state["stage"]] += 1
        cpu[state["stage"]] += e.inlinetime
        rows.append(dict(file=where,line=line,name=label,calls=e.callcount,self_s=e.inlinetime,
                         inclusive_s=e.totaltime,category=classify(code,e),native_ns=ns,**state))
    return dict(case=name,repeats=n,sha256=expected,bootstrap=bootstrap,replay_ns=elapsed,
                native_ns=sum(r["native_ns"] for r in rows),counts=counts,cpu=cpu,stats=stats,rows=rows)


def allocations(name):
    sys.path.append(str(next((W/"c12").glob("lib/*/site-packages"))))
    import memray
    fn,args = (scenario,()) if name == "scenario" else setup(name)
    fn(*args)
    with tempfile.TemporaryDirectory(dir=W) as temp:
        path = Path(temp)/"alloc.bin"
        with memray.Tracker(str(path), trace_python_allocators=True):
            fn(*args)
        reader = memray.FileReader(str(path))
        return dict(case=name,peak=reader.metadata.peak_memory,events=reader.metadata.total_allocations,
                    allocated=sum(r.size for r in reader.get_allocation_records() if r.size>0))


def collect(allocate):
    os.sched_setaffinity(0,{int(os.environ.get("CPU","0"))})
    with gzip.open(B/("allocations.jsonl.gz" if allocate else "census.jsonl.gz"),"wt") as output:
        for panel in ("web","tools","data","http","crypto","scenario","controls"):
            cohort = "ape" if panel in ("scenario","crypto") else "c12"
            for name,count in (cases(panel) if panel != "scenario" else {panel:1}).items():
                with tempfile.TemporaryDirectory(dir=W) as d:
                    cwd = W/"compiled" if name=="scenario" else Path(d)
                    settings = dict(os.environ,PYTHONPATH=f"{F}:{W}/c12-src:{cwd}",PYTHONHASHSEED="42",
                                    PYTEST_DISABLE_PLUGIN_AUTOLOAD="1",POLARS_MAX_THREADS="1",
                                    FRONTIER_RESULT=d+"/state.json")
                    path = Path(d)/"data"
                    args = [W/cohort/"bin/python",Path(__file__).resolve(),name,str(0 if allocate else count),path]
                    proc = subprocess.run(args,cwd=cwd,env=settings,capture_output=True)
                    if proc.returncode or not path.exists():
                        row = dict(case=name,error=(proc.stdout+proc.stderr).decode(errors="replace")[-900:])
                    else:
                        row = json.loads(path.read_text())
                    print(name,row.get("error","ok"),flush=True)
                    print(json.dumps(row),file=output,flush=True)


if __name__ == "__main__":
    if len(sys.argv)<=2:
        collect("--allocate" in sys.argv)
    else:
        data = profile(sys.argv[1],int(sys.argv[2])) if int(sys.argv[2]) else allocations(sys.argv[1])
        Path(sys.argv[3]).write_text(json.dumps(data,default=str))
