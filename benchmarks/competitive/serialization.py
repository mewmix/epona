"""Materialized JSON throughput on a common contract, with separate probes."""

import argparse
from importlib.metadata import version
import json
import os
from pathlib import Path
import random
import resource
import runpy
import statistics
import subprocess
import sys
import time

import msgspec
import orjson
import pyperformance
import rapidjson
import simdjson
import ujson

from baseline import median_ratio


ENGINES = {
    "cpython": json.loads, "orjson": orjson.loads, "msgspec": msgspec.json.Decoder().decode,
    "ujson": ujson.loads, "python-rapidjson": rapidjson.loads,
    "pysimdjson": simdjson.Parser().parse,
}
CASES = ("pyperformance", "many-ascii-records", "unicode-records")
PROBES = {
    "malformed": b'[1, "two", ]',
    "unicode_error_offset": '["μ", true, ]'.encode(),
    "duplicate_keys": b'{"x":1,"x":2}',
    "lone_surrogate": b'"\\ud800"',
    "malformed_utf8": b'"\xff"',
    "decimal_signed_zero": b'-0.0',
    "subnormal": b'5e-324',
    "float_overflow": b'1e99999',
    "nonfinite": b'[NaN,-Infinity,Infinity]',
    "large_exact_integer": b'1208925819614629174706177',
    "utf16": '[1,2]'.encode("utf-16"),
    "deep_nesting": b'[' * 700 + b'0' + b']' * 700,
}


def decode(engine, document):
    parser = ENGINES[engine]
    if engine == "pysimdjson":
        return parser(document, recursive=True)
    return parser(document)


def materialized_signature(value):
    return json.dumps(value, separators=(",", ":"), ensure_ascii=True)


def corpus(case):
    benchmark_path = Path(pyperformance.__file__).parent / "data-files/benchmarks/bm_json_loads/run_benchmark.py"
    data = runpy.run_path(str(benchmark_path))
    if case == "pyperformance":
        return [json.dumps(data[item]).encode() for item in ("DICT", "TUPLE", "DICT_GROUP")]
    record = data["DICT"]
    rows = [dict(record, id=i, first_name=name) for i, name in enumerate(
        ("plain" if case == "many-ascii-records" else "渋谷 Αθήνα café 🦋") for _ in range(2500)
    )]
    return [json.dumps(rows, ensure_ascii=False).encode()]


def worker(engine, case):
    docs = corpus(case)
    for document in docs:
        assert materialized_signature(decode(engine, document)) == materialized_signature(json.loads(document))

    parser = ENGINES[engine]
    if engine == "pysimdjson":
        def parse(document):
            return parser(document, recursive=True)
    else:
        parse = parser

    def repeat(count):
        start = time.perf_counter_ns()
        cpu = time.process_time_ns()
        for _ in range(count):
            for document in docs:
                parse(document)
        return time.perf_counter_ns() - start, time.process_time_ns() - cpu

    repeats = 1
    while repeat(repeats)[0] < 7_000_000 and repeats < 4096:
        repeats *= 2
    wall, cpu = repeat(repeats)
    print(json.dumps({
        "documents": len(docs) * repeats, "bytes": sum(map(len, docs)) * repeats,
        "wall_ns_per_group": wall / repeats, "cpu_ns_per_group": cpu / repeats,
        "peak_rss_kib": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
    }))


def contract_results():
    result = {}
    for name, document in PROBES.items():
        result[name] = {}
        for engine in ENGINES:
            try:
                value = decode(engine, document)
                result[name][engine] = {"signature": materialized_signature(value)}
            except Exception as error:
                result[name][engine] = {
                    "error": type(error).__name__,
                    "args_repr": [repr(arg) for arg in error.args],
                    "position": getattr(error, "pos", None),
                }
    return result


def main():
    if sys.argv[1:2] == ["--worker"]:
        worker(*sys.argv[2:])
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=15)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("--samples must be positive")
    os.sched_setaffinity(0, {args.cpu})
    rng = random.Random(590123)
    samples = {case: {engine: [] for engine in ENGINES} for case in CASES}
    jobs = [(case, engine) for case in CASES for engine in ENGINES]
    for block in range(args.samples):
        rng.shuffle(jobs)
        for position, (case, engine) in enumerate(jobs):
            sample = json.loads(subprocess.check_output([sys.executable, __file__, "--worker", engine, case]))
            samples[case][engine].append(dict(sample, block=block, position=position))
    summary = {}
    for case, engines in samples.items():
        reference = [sample["wall_ns_per_group"] for sample in engines["cpython"]]
        summary[case] = {}
        for engine, runs in engines.items():
            times = [sample["wall_ns_per_group"] for sample in runs]
            summary[case][engine] = {"median_ns_per_group": statistics.median(times),
                                     **median_ratio(times, reference)}
    args.output.write_text(json.dumps({
        "category": "B", "cpu": args.cpu, "python": sys.version,
        "versions": {name: version(name) for name in
                     ("msgspec", "orjson", "pysimdjson", "python-rapidjson", "ujson", "pyperformance")},
        "summary": summary, "samples": samples, "contract_probes": contract_results(),
    }, indent=2) + "\n")


if __name__ == "__main__":
    main()
