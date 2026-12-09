"""Run the same diagnostic workloads across isolated interpreters and wheels."""

import argparse
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import tempfile
import time

from baseline import median_ratio
from ethereum_workloads import ETHEREUM_WORKLOADS


WORKLOADS = ("range_sum", "range_affine", "sequence_sum", "json_decode")
PROBE = """
from importlib.metadata import PackageNotFoundError, version
import json, platform, sys
jit = getattr(sys, '_jit', None)
extra = {}
for package in ('cinderx', 'Nuitka'):
    try:
        extra[package] = version(package)
    except PackageNotFoundError:
        pass
print(json.dumps(dict(
    implementation=platform.python_implementation(),
    version=sys.version,
    native_jit=jit.is_enabled() if jit else None,
    installed_competitors=extra,
)))
"""


def engine(spec):
    label, separator, path = spec.partition("=")
    if not separator or not label or not Path(path).is_file():
        raise argparse.ArgumentTypeError("expected label=/absolute/path/to/executable")
    return label, str(Path(path).absolute())


def run(args):
    engines = {args.reference[0]: (args.reference[1], "stock", False)}
    for variants, mode, jit in ((args.stock + args.cinderx, "stock", False), (args.cpython_jit, "stock", True),
                                (args.epona_wheel, "compiler_free", False)):
        for label, path in variants:
            if label in engines:
                raise ValueError(f"Duplicate engine label {label}")
            engines[label] = path, mode, jit
    rng = random.Random(761322)
    os.sched_setaffinity(0, {args.cpu})
    workloads = tuple(dict.fromkeys(args.workload or WORKLOADS))
    variants = {label: {} for label in engines}
    samples = {case: {label: [] for label in engines} for case in workloads}
    worker = str(Path(__file__).with_name("baseline.py").absolute())
    overrides = dict(args.worker_override)
    cinderx = dict(args.cinderx)
    if overrides.keys() - engines.keys():
        raise ValueError("Every worker override must name a declared engine")
    with tempfile.TemporaryDirectory(prefix="epona-transparent-") as tmp:
        def environment(label):
            _, mode, jit = engines[label]
            env = dict(os.environ, PYTHONHASHSEED="0", PYTHON_JIT=str(int(jit)))
            for key in ("PYTHONPATH", "ZIG", "ZIG_LIB_DIR", "EPONA_CACHE_DIR"):
                env.pop(key, None)
            env.pop("EPONA_COMPETITIVE_CINDERX_THRESHOLD", None)
            env["APE_DATA_FOLDER"] = str(Path(tmp) / "ape" / label)
            if label in cinderx:
                env["EPONA_COMPETITIVE_CINDERX_THRESHOLD"] = str(args.cinderx_threshold)
            if mode == "compiler_free":
                env["PATH"] = str(Path(tmp) / "no-bin")
            return env

        for label, (path, mode, jit) in engines.items():
            probe = json.loads(subprocess.check_output([path, "-c", PROBE], env=environment(label)))
            if jit and not probe["native_jit"]:
                raise RuntimeError(f"{label} did not enable the CPython native JIT")
            variants[label] = dict(probe, epona=mode == "compiler_free", worker_override=label in overrides)
        combinations = [(case, label) for case in workloads for label in engines]
        for i in range(args.samples):
            rng.shuffle(combinations)
            for position, (case, label) in enumerate(combinations):
                path, mode, _ = engines[label]
                cache = str(Path(tmp) / f"{case}-{label}-{i}")
                start = time.perf_counter_ns()
                raw = subprocess.check_output([path, overrides.get(label, worker),
                                               "--worker", mode, case, cache, "0"],
                                              env=environment(label))
                elapsed = time.perf_counter_ns() - start
                sample = json.loads(raw)
                samples[case][label].append(dict(sample, block=i, position=position, process_wall_ns=elapsed))

    summary = {}
    for case, runs in samples.items():
        if len({sample["result_sha256"] for series in runs.values() for sample in series}) != 1:
            raise AssertionError(f"Output parity failed for {case}")
        summary[case] = {}
        for label, series in runs.items():
            summary[case][label] = {}
            for key in ("wall_ns", "process_wall_ns"):
                times = [sample[key] for sample in series]
                reference = [sample[key] for sample in runs[args.reference[0]]]
                summary[case][label][key] = {"median": statistics.median(times), **median_ratio(times, reference)}
    args.output.write_text(json.dumps({"category": "A", "cpu": args.cpu, "variants": variants,
                                      "reference": args.reference[0], "summary": summary, "raw": samples},
                                     indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, type=engine)
    for option in ("stock", "cpython-jit", "cinderx", "epona-wheel"):
        parser.add_argument(f"--{option}", action="append", default=[], type=engine)
    parser.add_argument("--cinderx-threshold", type=int, default=4)
    parser.add_argument("--worker-override", action="append", default=[], type=engine,
                        help="label=/path/to/baseline.py next to the unchanged compiled workload module")
    parser.add_argument("--workload", action="append", choices=(*WORKLOADS, *ETHEREUM_WORKLOADS))
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.samples < 1 or args.cinderx_threshold < 1:
        parser.error("--samples and --cinderx-threshold must be positive")
    run(args)


if __name__ == "__main__":
    main()
