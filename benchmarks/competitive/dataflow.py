"""Measure the same dataflow and application calls across transparent engines.

Run from this checkout with fully qualified interpreter and source paths. Examples
and the fixture split are recorded in COMPETITIVE_LEDGER.md.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import os
import random
import resource
import statistics
import subprocess
import sys
import time
from pathlib import Path

from app_census import build_workload
from workloads import setup as setup_existing


APPLICATIONS = (
    "jsonschema", "json_decode", "pydantic", "csv", "networkx_graph",
    "django_template", "jinja2_render", "pyperf_spectral_norm", "pyperf_fannkuch",
    "pyperf_deltablue", "ethereum-ape-calldata", "ethereum-web3-codec",
    "sqlalchemy_compile", "sympy_expand", "black_format", "pygments_highlight",
)
DIAGNOSTICS = ("fold", "generator", "records", "decode_records", "decode_only", "membership")


def fold(values):
    selected = []
    for value in values:
        if value > 0:
            selected.append(value * 3 - 1)
    return sum(selected), len(selected), sum(selected)


def records(rows):
    selected = []
    for row in rows:
        if row["keep"] > 0:
            selected.append(row["amount"] * 3 - 1)
    return sum(selected), len(selected)


def generator(values):
    return sum(value * 3 - 1 for value in values if value > 0)


def membership(values, allowed):
    count = 0
    for value in values:
        if value in allowed:
            count += 1
    return count


def setup(case, size, variant):
    if case in ("fold", "generator"):
        values = [i % 101 - 50 for i in range(size)]
        fn = fold if case == "fold" else generator
        return fn, (tuple(values) if variant == "tuple" else values,)
    if case == "membership":
        cardinality = max(1, size // 10) if variant == "duplicates" else size
        allowed = [i % cardinality for i in range(size)]
        values = list(range(cardinality // 2, cardinality // 2 + size))
        return membership, (values, allowed)
    if case in ("records", "decode_records", "decode_only"):
        rows = [{"keep": i % 5 if variant != "sparse" else int(i % 100 == 0), "amount": i % 301}
                for i in range(size)]
        if variant == "nested":
            for row in rows:
                row["metadata"] = {"nested": [1, 2, 3]}
        if case == "records":
            return records, (tuple(rows) if variant == "tuple" else rows,)
        document = json.dumps(rows)
        if variant == "malformed":
            document = document[:-1]
        if case == "decode_only":
            return json.loads, (document,)
        return lambda doc: records(json.loads(doc)), (document,)
    if case == "pydantic":
        from pydantic import TypeAdapter
        from typing_extensions import TypedDict

        class Record(TypedDict):
            name: str
            index: int
            active: bool

        adapter = TypeAdapter(list[Record])
        data = [{"name": f"row-{i}", "index": i, "active": i % 2 == 0} for i in range(size)]
        return adapter.validate_python, (data,)
    if case == "csv":
        def read_csv(text):
            return list(csv.DictReader(io.StringIO(text)))

        return read_csv, ("name,index,active\n" + "".join(f"row-{i},{i},{i % 2}\n" for i in range(size)),)
    if case in ("jsonschema", "json_decode") or case.startswith("ethereum-"):
        return setup_existing(case)
    func, args, _ = build_workload(case)
    return func, args


def worker(case, size, variant, mode, calls, trace):
    compiler_cache = os.environ["EPONA_CACHE_DIR"]
    runtime = None
    if mode == "epona":
        import epona

        runtime = epona.install(enable_zig_jit=False, loop_threshold=2, hot_threshold=4,
                                cache_dir=compiler_cache)
    if mode == "cinderx":
        import cinderx
        from cinderx import jit

        cinderx.init()
        jit.enable()
        jit.compile_after_n_calls(4)
        assert cinderx.is_initialized() and jit.is_enabled()
    fn, args = setup(case, size, variant)
    if mode not in {"stock", "epona", "cinderx"}:
        from dataflow_alternatives import implementation

        if case != "decode_records":
            raise ValueError("alternative APIs are defined for the JSON pipeline")
        fn = implementation(mode, records)

    def invoke():
        try:
            return fn(*args)
        except json.JSONDecodeError as exc:
            if variant != "malformed":
                raise
            return type(exc).__name__, exc.msg, exc.pos

    start_children = resource.getrusage(resource.RUSAGE_CHILDREN)
    start_wall = time.perf_counter_ns()
    start_cpu = time.process_time_ns()
    first = invoke()
    first_ns = time.perf_counter_ns() - start_wall
    cold_end = time.perf_counter_ns()
    for _ in range(3):
        last = invoke()
    if trace:
        import tracemalloc

        tracemalloc.start()
    warm_start = time.perf_counter_ns()
    for _ in range(calls):
        last = invoke()
    warm_ns = time.perf_counter_ns() - warm_start
    complete = time.perf_counter_ns() - start_wall
    cpu_ns = time.process_time_ns() - start_cpu
    peak_rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    end_children = resource.getrusage(resource.RUSAGE_CHILDREN)
    children_cpu = ((end_children.ru_utime - start_children.ru_utime)
                    + (end_children.ru_stime - start_children.ru_stime))
    allocation_peak = tracemalloc.get_traced_memory()[1] if trace else None
    if trace:
        tracemalloc.stop()
    assert first == last
    stats = runtime.stats() if runtime else {}
    telemetry = stats.get("tier3", {})
    tier1 = stats.get("tier1", {})
    target = getattr(fn, "__code__", None)
    target_stats = epona.hook.code_stats(target) if runtime and target else {}
    assert not runtime or not telemetry["zig_compiled"]
    return {
        "result": hashlib.sha256(repr(last).encode()).hexdigest(),
        "first_ns": first_ns, "attachment_ns": warm_start - cold_end,
        "warm_ns_per_call": warm_ns / calls, "complete_ns": complete, "cpu_ns": cpu_ns,
        "peak_rss_kib": peak_rss, "python_traced_peak_bytes": allocation_peak,
        "children_cpu_ns": round(children_cpu * 1e9), "children_peak_rss_kib": end_children.ru_maxrss,
        "cinderx_target_compiled": jit.is_jit_compiled(fn) if mode == "cinderx" else None,
        "tier1_hits": tier1.get("hits", 0), "tier1_fallbacks": tier1.get("fallbacks", 0),
        "native_hits": telemetry.get("native_hits", 0), "eval_calls": telemetry.get("eval_calls", 0),
        "compile_triggers": telemetry.get("compile_triggers", 0), "rejected": telemetry.get("rejected", 0),
        "compile_ms": telemetry.get("total_compile_ms", 0),
        "coverage": telemetry.get("native_coverage", 0), "target": target_stats,
        "functions": [rec for rec in telemetry.get("functions", ()) if rec["tier"] != "rejected"],
    }


def campaign(args):
    os.sched_setaffinity(0, {args.cpu})
    rng = random.Random(338201)
    samples = []
    errors = []
    versions = {}
    engines = {}
    for definition in args.engine:
        label, command = definition.split("=", 1)
        executable, _, epona_source = command.partition(",")
        env = dict(os.environ, PYTHONHASHSEED="0", EPONA_CACHE_DIR=str(args.output.parent / ".dataflow-cache"))
        env.pop("PYTHONPATH", None)
        mode = "stock"
        if epona_source:
            env["PYTHONPATH"] = epona_source
            env["PATH"] = "/nonexistent"
            mode = "epona"
        if label == "cinderx":
            mode = "cinderx"
        if args.alternatives and label != "stock" and not epona_source:
            mode = label
        versions[label] = subprocess.check_output([executable, "-VV"], text=True, env=env).strip()
        engines[label] = executable, mode, env
    cases = [(case, int(size), variant) for case, size, variant in (s.split(":") for s in args.case)]
    if any(case not in (*DIAGNOSTICS, *APPLICATIONS) or size < 1 for case, size, _ in cases):
        raise ValueError("cases must name a known workload and use a positive size")
    tasks = [(label, *case) for label in engines for case in cases]
    for sample_index in range(args.samples):
        rng.shuffle(tasks)
        for label, case, size, variant in tasks:
            executable, mode, env = engines[label]
            call_count = 1 if case == "membership" and size >= 10_000 else args.calls
            command = [executable, str(Path(__file__).resolve()), "--worker", case, str(size),
                       variant, mode, str(call_count)]
            if args.trace:
                command.append("--trace")
            start = time.perf_counter_ns()
            meta = {"engine": label, "case": case, "size": size, "variant": variant, "sample": sample_index}
            try:
                result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=120)
            except subprocess.TimeoutExpired:
                errors.append(dict(meta, error="worker exceeded 120 seconds"))
                continue
            process_ns = time.perf_counter_ns() - start
            if result.returncode != 0:
                errors.append(dict(meta, exit_code=result.returncode, stderr=result.stderr))
                continue
            samples.append(dict(meta, process_ns=process_ns, **json.loads(result.stdout)))
    summary = []
    for case, size, variant in cases:
        comparable = [row for row in samples if (row["case"], row["size"], row["variant"]) == (case, size, variant)]
        if len({row["result"] for row in comparable}) > 1:
            errors.append({"case": case, "size": size, "variant": variant, "error": "output mismatch"})
        for label in engines:
            series = [row for row in comparable if row["engine"] == label]
            if series:
                summary.append({"case": case, "size": size, "variant": variant, "engine": label,
                                "warm_ns_per_call": statistics.median(row["warm_ns_per_call"] for row in series),
                                "process_ns": statistics.median(row["process_ns"] for row in series)})
    args.output.write_text(json.dumps({"category": "B" if args.alternatives else "A",
                                      "versions": versions, "cpu": args.cpu, "trace": args.trace,
                                      "summary": summary, "samples": samples, "errors": errors}, indent=2) + "\n")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--worker", nargs=5, metavar=("CASE", "SIZE", "VARIANT", "MODE", "CALLS"))
    parser.add_argument("--engine", action="append")
    parser.add_argument("--case", action="append")
    parser.add_argument("--calls", type=int, default=8)
    parser.add_argument("--samples", type=int, default=5)
    parser.add_argument("--cpu", type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument("--trace", action="store_true")
    parser.add_argument("--alternatives", action="store_true", help="compare different implementations of the same JSON pipeline")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    if args.worker:
        case, size, variant, mode, calls = args.worker
        print(json.dumps(worker(case, int(size), variant, mode, int(calls), args.trace)))
    else:
        campaign(args)


if __name__ == "__main__":
    main()
