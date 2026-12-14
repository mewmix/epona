"""Randomized paired fresh workers using the frozen coverage/measure.py protocol."""
import argparse
import gzip
import json
import os
from pathlib import Path
import random
import subprocess
import sys
import time

from portfolio import PYTHON, LIBRARIES, CONTROLS

HERE = Path(__file__).resolve().parent
FULL = dict(enable_record_loops=True, enable_guarded_objects=True,
            enable_object_vm=True, enable_normalized_convolution=True)
CANDIDATE = dict(FULL, enable_library_pipelines=True)
FLAGS = {
    "c870074": dict(enable_record_loops=True, enable_normalized_convolution=True),
    "2da0822": FULL, "d0dc945": FULL, "staged": FULL, "on": CANDIDATE,
    "off": {}, "vm": dict(enable_object_vm=True),
    "records": dict(enable_record_loops=True), "guarded": dict(enable_guarded_objects=True),
    "convolution": dict(enable_normalized_convolution=True),
    "no_vm": dict(CANDIDATE, enable_object_vm=False),
    "no_records": dict(CANDIDATE, enable_record_loops=False),
    "no_guarded": dict(CANDIDATE, enable_guarded_objects=False),
    "no_conv": dict(CANDIDATE, enable_normalized_convolution=False),
    "no_gen": dict(CANDIDATE, enable_generator_fusion=False),
    "no_lib": FULL, "no_tier1": dict(CANDIDATE, enable_tier1=False),
    "eager": dict(CANDIDATE, lazy_initialization=False),
}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--root", type=Path, default=Path("/tmp"))
    p.add_argument("--candidate", type=Path, default=HERE.parents[2]/"src")
    p.add_argument("--modes", nargs="+", default=["stock", "wheel", "main", "c870074",
                                                 "2da0822", "d0dc945", "staged", "on", "off"])
    p.add_argument("--blocks", type=int, default=3)
    p.add_argument("--cases", nargs="+")
    p.add_argument("--suite", choices=["frozen", "holdout", "objects"], default="frozen")
    p.add_argument("--diagnostic", action="store_true")
    p.add_argument("--pypy")
    p.add_argument("--cx")
    p.add_argument("--output", required=True)
    args = p.parse_args()
    if args.suite == "steady":
        cases = PYTHON + LIBRARIES
    elif args.suite == "frozen":
        cases = PYTHON + LIBRARIES + CONTROLS
    else:
        from holdout import HOLDOUT, OBJECTS
        cases = HOLDOUT if args.suite == "holdout" else OBJECTS
    paths = {k: args.root/k/"src" for k in ("main", "c870074", "2da0822", "d0dc945")}
    paths.update(wheel=args.root/"wheel", staged=args.root/"48ab566"/"src",
                 stock="", stock314="", pypy="", cinder="")
    rng = random.Random(3024)
    with gzip.open(args.output, "wt") as out:
        for block in range(args.blocks):
            tasks = [(c, m) for c in args.cases or cases for m in args.modes]
            rng.shuffle(tasks)
            for case, mode in tasks:
                exe = {"pypy": args.pypy, "stock314": args.cx, "cinder": args.cx}.get(mode, sys.executable)
                cmd = [exe, str(HERE/"measure.py"), "--worker", case, mode]
                if args.diagnostic:
                    cmd.append("--diagnostic")
                env = dict(os.environ, PYTHONPATH=str(paths.get(mode, args.candidate)),
                           PYTHONHASHSEED="0", OPENBLAS_NUM_THREADS="1", POLARS_MAX_THREADS="1",
                           QUALIFY_FLAGS=json.dumps(FLAGS.get(mode, {})), QUALIFY_SUITE=args.suite)
                start = time.perf_counter_ns()
                try:
                    data = subprocess.check_output(cmd, env=env, timeout=180, stderr=subprocess.PIPE)
                    elapsed = time.perf_counter_ns() - start
                    row = dict(json.loads(data), process_ns=elapsed)
                except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as exc:
                    row = dict(error=str(exc), stderr=(exc.stderr or b"").decode(errors="replace")[-3000:])
                row.update(case=case, mode=mode, block=block)
                print(json.dumps(row), file=out, flush=True)
                print(block, case, mode, row.get("digest", "ERROR")[:8], flush=True)


if __name__ == "__main__":
    main()
