"""Randomized complete processes, with separate in-process panel observations."""
import gc
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

F = Path(__file__).resolve().parent
C = F.parent
W = Path(os.environ["W"])
B = C / "results/workload-frontier"
sys.path.insert(0, str(C))
clock = time.perf_counter


def digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()


def setup(name):
    if name.startswith("app-"):
        import apps
        return apps.setup(name[4:]), ()
    if name.startswith("chain-"):
        import chain
        return chain.setup(name[6:]), ()
    import workloads
    return workloads.setup(name)


def measure(fn, args, count):
    before = gc.get_stats() if sys.implementation.name == "cpython" else []
    cpu, thread = time.process_time(), time.thread_time()
    t = clock()
    for _ in range(count):
        result = fn(*args)
    elapsed = clock() - t
    return dict(wall=elapsed, thread=time.thread_time()-thread, cpu=time.process_time()-cpu,
                calls=count, digest=digest(result),
                collections=[y['collections']-x['collections'] for x,y in zip(before, gc.get_stats())] if before else [])


def worker(panel, mode, output):
    import engine
    runtime, bootstrap = engine.start(mode)
    data = dict(bootstrap=bootstrap, cases={})
    if panel.startswith("ape-"):
        from lifecycle import launch
        data.update(launch(panel[4:]))
    else:
        for name, count in cases(panel).items():
            record = data["cases"][name] = {}
            try:
                t = clock()
                fn, args = setup(name)
                record["setup"] = clock() - t
                record["first"] = measure(fn, args, 1)
                record["warm"] = measure(fn, args, count)
                assert record["first"]["digest"] == record["warm"]["digest"]
                record["cumulative"] = engine.report(mode, runtime)
            except Exception:
                record["error"] = traceback.format_exc()[-1200:]
    data.update(stats=engine.report(mode, runtime), cpu=time.process_time(),
                thread=time.thread_time(), rss=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
                children_cpu=sum(resource.getrusage(resource.RUSAGE_CHILDREN)[:2]))
    Path(output).write_text(json.dumps(data, default=str))


def cases(panel):
    if panel == "controls":
        from workloads import WORKLOADS
        return dict.fromkeys(WORKLOADS, 20)
    if panel == "crypto":
        from ethereum_workloads import ETHEREUM_WORKLOADS
        from chain import CASES
        return dict.fromkeys(ETHEREUM_WORKLOADS, 128) | {"chain-"+k:v for k,v in CASES.items()}
    from apps import PANELS
    return {"app-"+k:v for k,v in PANELS[panel].items()}


def execute(panel, cohort, mode, block, root):
    venv = W / ("pp" if mode == "pypy" else cohort) / "bin"
    src = W / (("c12" if cohort == "ape" else cohort) + "-src")
    cache = W / "persistent" / cohort / panel if mode == "persistent" else root / "cache"
    out = root / "out.json"
    env = dict(os.environ, PATH=str(venv)+":"+os.environ["PATH"], PYTHONPATH=f"{src}:{F}",
               EPONA_CACHE_DIR=str(cache), PYTHONHASHSEED="42", POLARS_MAX_THREADS="1",
               RAYON_NUM_THREADS="1", PYTEST_DISABLE_PLUGIN_AUTOLOAD="1")
    cwd = root
    cmd = [venv/"python", Path(__file__).resolve(), "worker", panel, mode, out]
    if panel.startswith("ape-"):
        cwd = root / "project"
        source = W / "fixture" if panel == "ape-compile" else W / "compiled"
        shutil.copytree(source, cwd)
        env.pop("PYTEST_DISABLE_PLUGIN_AUTOLOAD")
        env.update(PYTHONPATH=f"{src}:{F}:{cwd}", FRONTIER_RESULT=str(root/"state.json"))
        if mode == "direct":
            cmd = [venv/"ape", "--help"]
    row = dict(panel=panel, cohort=cohort, mode=mode, block=block)
    t = clock()
    try:
        process = subprocess.run(cmd, env=env, cwd=cwd, capture_output=True, timeout=120)
        row.update(process=clock()-t, exit=process.returncode)
        if out.exists():
            row.update(json.loads(out.read_text()))
        if process.returncode or ("error" in row) or (mode != "direct" and not out.exists()):
            row["log"] = (process.stdout+process.stderr).decode(errors="replace")[-1800:]
        elif mode == "direct" or panel == "ape-help":
            row["help"] = digest(process.stdout)
        if panel in ("ape-compile","ape-cached") and not process.returncode:
            manifest = json.loads((cwd/".build/__local__.json").read_text())
            types = manifest["contractTypes"]
            assert {"Store","Cash","Ticket","Vault"} <= types.keys()
            row["contracts"] = digest(json.dumps(types, sort_keys=True))
        if (root/"state.json").exists():
            row["state"] = json.loads((root/"state.json").read_text())
    except subprocess.TimeoutExpired:
        row.update(error="timeout", process=clock()-t)
    return row


def run(panels, blocks=7, label=None):
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "0"))})
    rng = random.Random(617)
    target = B / ((label or panels[0])+".jsonl.gz")
    with gzip.open(target, "wt") as log:
        for block in range(blocks):
            queue = []
            for panel in panels:
                for cohort in (["ape"] if panel.startswith("ape-") or panel == "crypto" else ["c12","c14"]):
                    modes = ["stock","pre","jit"]
                    if cohort != "ape":
                        modes += ["cinder" if cohort == "c14" else "pypy"]
                    if panel == "controls":
                        modes += ["import","persistent","t1","t2","t3"]
                    if panel == "ape-help":
                        modes += ["direct"]
                    queue.extend((panel,cohort,m) for m in modes)
            rng.shuffle(queue)
            for job in queue:
                with tempfile.TemporaryDirectory(dir=W) as path:
                    row = execute(*job, block, Path(path))
                print(json.dumps(row), file=log, flush=True)
                print(block,*job,round(row["process"],3), row.get("exit"),
                      [k for k,v in row.get("cases",{}).items() if "error" in v], flush=True)
                if "log" in row:
                    print(row["log"][-500:], flush=True)


if __name__ == "__main__":
    if sys.argv[1] == "worker":
        worker(*sys.argv[2:])
    else:
        run(sys.argv[1].split(","), int(sys.argv[2]) if len(sys.argv)>2 else 7,
            sys.argv[3] if len(sys.argv)>3 else None)
