"""Run upstream pyperformance worker files from the installed distribution."""
import gzip
import json
import os
import random
import subprocess
import sys
import tempfile
import time
import tomllib
from pathlib import Path
from bench import C, B, F, W

PRIOR = ["deltablue","django_template","json_loads","meteor_contest","richards"]


EXTENDED = """
argparse argparse_subparsers chaos comprehensions coroutines deepcopy float gc_collect
generators json_dumps logging nbody nqueens pickle pickle_dict pickle_list pickle_pure_python
regex_effbot richards_super sqlite_synth telco typing_runtime_protocols unpack_sequence
unpickle unpickle_list unpickle_pure_python
""".split()


def directory(venv):
    return next(venv.glob("lib/*/site-packages/pyperformance/data-files/benchmarks"))


def definitions():
    root = directory(W/"c12")
    for line in (root/"MANIFEST").read_text().splitlines():
        if "<local" not in line or line.startswith("#"):
            continue
        key, ref = line.split()
        base = ref[7:-1] if ":" in ref else key
        folder = root/("bm_"+base)
        meta = folder/("bm_"+key+".toml" if ":" in ref else "pyproject.toml")
        options = tomllib.loads(meta.read_text())["tool"]["pyperformance"].get("extra_opts", [])
        yield key, (folder.name, options)


def worker(name, spec, cohort, mode, block, path, overlay=None):
    env = W / ("pp" if mode == "pypy" else cohort)
    script = directory(env)/spec[0]/"run_benchmark.py"
    sidecar = path/"engine.json"
    result = path/"pyperf.json"
    settings = dict(os.environ, FRONTIER_SIDECAR=str(sidecar), FRONTIER_ENGINE=mode,
                    EPONA_CACHE_DIR=str(path/"cache"), PYTHONHASHSEED="42",
                    PYTHONPATH=f"{C}/pyperformance_bootstrap:{F}:{W}/{cohort}-src")
    if overlay:
        settings["PYTHONPATH"] = str(overlay)+":"+settings["PYTHONPATH"]
    args = [env/"bin/python", script, *spec[1], "--worker","--worker-task=0","--loops=1",
            "--warmups="+os.environ.get("WARMUPS","1"),"--values=1","--output",result]
    data = dict(panel=name, cohort=cohort, mode=mode, block=block)
    t = time.perf_counter()
    with subprocess.Popen(args, env=settings, cwd=path, stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
        try:
            output = proc.communicate(timeout=60)[0]
            data.update(process=time.perf_counter()-t, exit=proc.returncode)
            if proc.returncode:
                raise ValueError(output.decode(errors="replace")[-600:])
            info = json.loads(sidecar.read_text())
            assert info["pid"] == proc.pid and info["mode"] == mode
            if mode == "cinder":
                assert info["stats"]["enabled"]
            if mode in ("jit","pre"):
                assert info["stats"]["tier3"]["eval_calls"] > 0
            payload = json.loads(result.read_text())
            run = payload["benchmarks"][0]["runs"][0]
            data.update(info, actual=payload["metadata"].get("name"), run=run,
                        warm=run["values"][0], first=run["warmups"][0][1])
        except Exception as exc:
            proc.kill()
            data.update(error=str(exc),process=time.perf_counter()-t)
    return data


if __name__ == "__main__":
    os.sched_setaffinity(0, {int(os.environ.get("CPU","0"))})
    specs = dict(definitions())
    rng = random.Random(123)
    label = sys.argv[1]
    names = PRIOR if label in ("official","steady") else [n for n in specs if n not in PRIOR]
    if label == "extended":
        names = EXTENDED
    if label == "additional":
        names = ("base64 gc_traversal go hexiom pathlib regex_compile regex_dna regex_v8 "
                 "spectral_norm sqlalchemy_declarative xml_etree").split()
    with gzip.open(B/(label+".jsonl.gz"),"wt") as f:
        for block in range(int(sys.argv[2])):
            jobs = [(n,c,m) for n in names for c in ("c12","c14")
                    for m in (["stock"] if label == "survey" else
                              ["stock","jit","pre","cinder" if c=="c14" else "pypy"])]
            rng.shuffle(jobs)
            for name,cohort,mode in jobs:
                with tempfile.TemporaryDirectory(dir=W) as d:
                    row = worker(name,specs[name],cohort,mode,block,Path(d))
                print(json.dumps(row), file=f, flush=True)
                print(block,name,cohort,mode,round(row["process"],3),row.get("error","")[-100:],flush=True)
