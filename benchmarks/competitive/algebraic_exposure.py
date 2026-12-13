"""Use the pinned workload-frontier factories and Ape scenario from 6386f77."""
import gzip
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter

HERE = Path(__file__).resolve()
ROOT = HERE.parents[2]
W = Path(os.environ.get("W", "/tmp/wf"))
FRONTIER = Path(os.environ.get("FRONTIER", "/tmp/af-frontier")) / "benchmarks/competitive/frontier"
PANELS = dict(data=["sympy", "networkx", "sklearn", "scipy", "statistics", "openpyxl", "rdflib"],
              eth=["nested", "evm"], ape=["ape"])


def setup(name):
    if name == "statistics":
        import statistics as st
        data = [(i*i) % 997 for i in range(4096)]
        return lambda: (st.variance(data), st.quantiles(data), st.covariance(data, data)), 5
    if name == "rdflib":
        from rdflib import Graph, Literal, Namespace
        ns = Namespace("urn:items:")
        graph = Graph()
        for i in range(400):
            graph.add((ns[str(i)], ns.amount, Literal(i % 17)))
        query = "SELECT ?v (COUNT(?s) AS ?n) WHERE { ?s <urn:items:amount> ?v } GROUP BY ?v"
        return lambda: sorted((int(v), int(n)) for v, n in graph.query(query)), 4
    if name == "ape":
        from lifecycle import launch

        def scenario():
            launch("script")
            return json.loads(Path(os.environ["FRONTIER_RESULT"]).read_text())["canonical"]
        return scenario, 1
    if name in PANELS["eth"]:
        import chain
        return chain.setup(name), chain.CASES[name]
    import apps
    return apps.setup(name), apps.PANELS["data"][name]


def census(prof):
    import dis
    from types import CodeType

    rows = []
    for stat in prof.getstats():
        c = stat.code
        if not isinstance(c, CodeType):
            continue
        where = c.co_filename.split("site-packages/")[-1].split("/tmp/rdf/")[-1]
        if not where.startswith(("networkx/", "sympy/", "sklearn/", "scipy/", "openpyxl/",
                                 "rdflib/", "ape", "eth/", "eth_abi/")) and not where.endswith("/statistics.py"):
            continue
        loops = sum(i.opname == "FOR_ITER" for i in dis.get_instructions(c))
        generators = sum(type(x) is CodeType and bool(x.co_flags & 32) for x in c.co_consts)
        rows.append(dict(path=where, line=c.co_firstlineno, fn=c.co_qualname, calls=stat.callcount,
                         self_s=stat.inlinetime, loops=loops, generators=generators,
                         names=c.co_names[:20], args=c.co_argcount))
    return sorted(rows, key=lambda row: -row["self_s"])


def worker(panel, mode, output):
    from bench import digest
    import engine
    runtime, bootstrap = engine.start("pre" if mode in ("base", "candidate") else "stock")
    cases = {}
    for name in PANELS[panel]:
        fn, count = setup(name)
        if mode == "profile":
            import cProfile
            profiler = cProfile.Profile()
            profiler.enable()
        start = perf_counter()
        for _ in range(count):
            result = fn()
        elapsed = perf_counter()-start
        if mode == "profile":
            profiler.disable()
        cases[name] = dict(calls=count, seconds=elapsed, digest=digest(result))
        if mode == "profile":
            cases[name]["executed"] = census(profiler)
    matches = []
    if runtime:
        matches = [r for r in runtime.stats()["tier3"]["functions"]
                   if any(x.startswith("aggregation:") for x in r["optimizations"])]
    Path(output).write_text(json.dumps(dict(cases=cases, matches=matches, bootstrap=bootstrap)))


def run(blocks):
    rng = random.Random(161)
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "0"))})
    dest = HERE.parent / "results/algebraic/exposure.jsonl.gz"
    expected = {}
    with gzip.open(dest, "wt") as log:
        for block in range(-1, blocks):
            jobs = [(p, m) for p in PANELS for m in (
                ["profile"] if block < 0 else ["stock", "base", "candidate"])]
            rng.shuffle(jobs)
            for panel, mode in jobs:
                with tempfile.TemporaryDirectory() as tmp:
                    root = Path(tmp)
                    cwd = root
                    if panel == "ape":
                        cwd = root / "project"
                        shutil.copytree(W / "compiled", cwd)
                    venv = W / ("c12" if panel == "data" else "ape") / "bin"
                    src = Path(os.environ.get("BASE", "/tmp/af-base")) / "src" if mode == "base" else ROOT / "src"
                    env = dict(os.environ, HOME=str(W/"home"), PATH=f"{venv}:{W}/bin:"+os.environ["PATH"],
                               PYTHONPATH=f"{src}:{FRONTIER}:{cwd}:/tmp/rdf", PYTHONHASHSEED="42",
                               OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1",
                               EPONA_CACHE_DIR=str(root/"cache"), FRONTIER_RESULT=str(root/"state.json"))
                    out = root / "out.json"
                    t = perf_counter()
                    subprocess.run([venv/"python", HERE, panel, mode, out], cwd=cwd, env=env, check=True)
                    seconds = perf_counter()-t
                    row = json.loads(out.read_text())
                    for name, case in row["cases"].items():
                        assert expected.setdefault(name, case["digest"]) == case["digest"], name
                    row.update(panel=panel, mode=mode, block=block, process_s=seconds)
                    print(json.dumps(row), file=log, flush=True)
                    print(block, panel, mode, round(seconds, 3), len(row["matches"]), flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 4:
        worker(*sys.argv[1:])
    else:
        run(int(sys.argv[1]) if len(sys.argv) > 1 else 7)
