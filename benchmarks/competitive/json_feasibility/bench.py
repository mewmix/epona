"""Paired complete-call JSON benchmarks with distinct transparent and API contracts."""

import argparse
from contextlib import ExitStack
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import sys
import time

from lab import DECODER_PROBES, NUMERIC, experiment
from workloads import APPLICATIONS, CONTROLS, setup


EQUIVALENT = ('orjson', 'msgspec', 'simdjson', 'fastsimdjson', 'yyjson')
PROBES = ('control', 'candidate', *DECODER_PROBES, *NUMERIC)
EPONA = ('frontier', 'integrated_numeric', *PROBES)
TRANSPARENT = ('stock', *EPONA)


def make_function(case, engine, contract, module=None):
    if case.startswith('numeric-'):
        if contract != 'transparent':
            raise ValueError('Use the paired numeric component contract')
        from numeric_workloads import numeric_setup

        return numeric_setup(case, module)
    fn, args, units, size = setup(case)
    if contract == 'transparent':
        return fn, args, units, size
    if engine == 'yyjson-parse':
        import yyjson_bridge

        return yyjson_bridge.parse_only, args, units, size
    if case.startswith('load-'):
        if engine == 'orjson':
            import orjson

            fn = orjson.loads
        elif engine == 'msgspec':
            import msgspec

            fn = msgspec.json.Decoder().decode
        elif engine == 'simdjson':
            import simdjson

            parser = simdjson.Parser()

            def fn(text):
                return parser.parse(text, recursive=True)
        elif engine == 'fastsimdjson':
            import fastsimdjson

            fn = fastsimdjson.loads
        elif engine == 'yyjson':
            import yyjson_bridge

            fn = yyjson_bridge.loads
    elif engine == 'orjson':
        import orjson

        def fn(value):
            return orjson.dumps(value).decode('utf-8')
    elif engine == 'msgspec':
        import msgspec

        encoder = msgspec.json.Encoder()

        def fn(value):
            return encoder.encode(value).decode('utf-8')
    elif engine == 'yyjson':
        import yyjson_bridge

        fn = yyjson_bridge.dumps
    else:
        def fn(value):
            return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
    return fn, args, units, size


def timed(fn, args, calls):
    cpu = time.process_time_ns()
    wall = time.perf_counter_ns()
    result = None
    for _ in range(calls):
        result = fn(*args)
    return result, time.perf_counter_ns() - wall, time.process_time_ns() - cpu


def result_digest(result, case, contract):
    if contract == 'equivalent' and case.startswith('dump-'):
        result = json.loads(result)
    data = repr(result) if isinstance(result, (bytes, str, tuple)) else json.dumps(result, separators=(',', ':'))
    return hashlib.sha256(data.encode('utf-8', 'surrogatepass')).hexdigest()


def worker(engine, case, contract, warm_calls):
    started = time.perf_counter_ns()
    with ExitStack() as stack:
        runtime = None
        if engine in EPONA:
            import epona

            assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
            runtime = stack.enter_context(epona.install(enable_zig_jit=False, hot_threshold=4, loop_threshold=2,
                                                       enable_decimal_json=engine == 'integrated_numeric'))
        stats = None
        scan_stats = None
        module = None
        if engine in PROBES:
            module = stack.enter_context(experiment(engine))
            stats = getattr(module, '_epona_shape_stats', None)
            scan_stats = getattr(module, '_epona_scan_stats', None)
        fn, args, units, size = make_function(case, engine, contract, module)
        decimal_before = epona.core.decimal_counts() if engine == 'integrated_numeric' else None
        before = stats() if stats else ()
        scan_before = scan_stats() if scan_stats else ()
        first, first_ns, first_cpu = timed(fn, args, 1)
        del first
        result, warm_ns, warm_cpu = timed(fn, args, warm_calls)
        ready_ns = time.perf_counter_ns() - started
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        telemetry = runtime.stats()['tier3'] if runtime else {}
        counters = dict(zip(('shape_hits', 'shape_misses', 'shape_disabled', 'raw_hits'),
                            (after - start for start, after in zip(before, stats())))) if stats else {}
        if scan_stats:
            counters.update(zip(('scan_spans', 'scan_units_skipped', 'scan_avx2_spans'),
                                (after - start for start, after in zip(scan_before, scan_stats()))))
        if decimal_before is not None:
            counters.update(zip(('decimal_reads', 'decimal_writes'),
                                (end - start for start, end in zip(decimal_before, epona.core.decimal_counts()))))
        if size is None and isinstance(result, (str, bytes)):
            size = len(result.encode('utf-8', 'surrogatepass')) if isinstance(result, str) else len(result)
        if case.startswith('requests-dump-'):
            size = len(result[0])
        if case == 'pyperf-dump':
            size = sum(len(json.dumps(v)) * len(repetitions) for v, repetitions in args[0])
        if telemetry.get('zig_compiled', 0) != 0:
            raise RuntimeError('Benchmark unexpectedly used Zig JIT')
        return {
            'first_ns': first_ns, 'first_cpu_ns': first_cpu,
            'warm_ns': warm_ns, 'warm_cpu_ns': warm_cpu, 'warm_calls': warm_calls,
            'ready_ns': ready_ns, 'peak_rss_kib': rss, 'units_per_call': units,
            'bytes_per_call': size, 'native_hits': telemetry.get('native_hits', 0),
            'compile_triggers': telemetry.get('compile_triggers', 0),
            'result_sha256': result_digest(result, case, contract),
            **counters,
            'text_sha256': (hashlib.sha256(result.encode('utf-8', 'surrogatepass')).hexdigest()
                            if isinstance(result, str) else None),
        }


def runs_per_worker(case):
    if case in ('pyperf-load', 'pyperf-dump'):
        return 30
    if case.endswith('-api') or case in ('web3-load', 'hooks', 'pretty'):
        return 5000
    if case.endswith('-deep'):
        return 1200
    if case.endswith('-unicode') or case.endswith('-long-string'):
        return 60
    return 15


def run(args):
    os.sched_setaffinity(0, {args.cpu})
    modules = {}
    for name in ('orjson', 'msgspec', 'pysimdjson', 'fastsimdjson', 'requests', 'Django', 'web3', 'pyperformance'):
        try:
            modules[name] = importlib.metadata.version(name)
        except importlib.metadata.PackageNotFoundError:
            pass
    rng = random.Random(13908)
    samples, errors, exclusions = [], [], []
    jobs = []
    for case in args.case:
        if args.contract != 'transparent' and case in (*APPLICATIONS, *CONTROLS):
            raise ValueError('Use the transparent contract for application and fallback cases')
        for engine in args.engine:
            if case.startswith('dump-'):
                if engine in ('simdjson', 'yyjson-parse'):
                    exclusions.append({'case': case, 'engine': engine, 'reason': 'no native encoding API for Python objects'})
                    continue
                if engine == 'fastsimdjson':
                    exclusions.append({'case': case, 'engine': engine, 'reason': 'only decoding is compared for this engine'})
                    continue
            jobs.append((case, engine))
    for block in range(args.samples):
        rng.shuffle(jobs)
        for case, engine in jobs:
            env = dict(os.environ, PYTHONHASHSEED='0')
            paths = [env['EPONA_JSON_LAB']]
            if engine in EPONA:
                paths.append(env['EPONA_JSON_FRONTIER'])
                env['PATH'] = '/nonexistent'
            env['PYTHONPATH'] = os.pathsep.join(paths)
            calls = args.calls or runs_per_worker(case)
            command = [sys.executable, __file__, '--worker', engine, case, args.contract, str(calls)]
            start = time.perf_counter_ns()
            result = subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)
            elapsed = time.perf_counter_ns() - start
            identity = dict(case=case, engine=engine, block=block)
            if result.returncode:
                errors.append(dict(identity, returncode=result.returncode, stderr=result.stderr))
            else:
                samples.append(dict(identity, process_ns=elapsed, **json.loads(result.stdout)))
    summary = []
    mismatches = []
    for case in args.case:
        rows = [s for s in samples if s['case'] == case]
        stock = {s['result_sha256'] for s in rows if s['engine'] == 'stock'}
        stock_text = {s['text_sha256'] for s in rows if s['engine'] == 'stock' and s['text_sha256'] is not None}
        for engine in args.engine:
            selected = [s for s in rows if s['engine'] == engine]
            if not selected:
                continue
            parity = bool(stock) and {s['result_sha256'] for s in selected} == stock
            if not parity and engine != 'yyjson-parse' and stock:
                mismatches.append({'case': case, 'engine': engine})
            summary.append(dict(case=case, engine=engine, semantic_parity=parity,
                                exact_text=({s['text_sha256'] for s in selected} == stock_text) if stock_text else None,
                                warm_ns_per_call=statistics.median(s['warm_ns'] / s['warm_calls'] for s in selected),
                                process_ns=statistics.median(s['process_ns'] for s in selected)))
    args.output.write_text(json.dumps(dict(contract=args.contract, python=sys.version, versions=modules, cpu=args.cpu,
                                           summary=summary, samples=samples, errors=errors, exclusions=exclusions,
                                           mismatches=mismatches), indent=2) + '\n')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--engine', action='append', choices=(*TRANSPARENT, *EQUIVALENT, 'yyjson-parse'))
    parser.add_argument('--case', action='append')
    parser.add_argument('--contract', choices=('transparent', 'equivalent', 'parse-only'), default='transparent')
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--calls', type=int)
    parser.add_argument('--cpu', type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument('--output', type=Path)
    parser.add_argument('--worker', nargs=4)
    args = parser.parse_args()
    if args.worker:
        engine, case, contract, calls = args.worker
        print(json.dumps(worker(engine, case, contract, int(calls))))
    else:
        if not args.engine or not args.case or not args.output or args.samples < 1:
            parser.error('Supply an engine, a workload, output and positive sample count')
        if args.contract == 'transparent' and any(e not in TRANSPARENT for e in args.engine):
            parser.error('Alternative APIs require a separate comparison contract')
        run(args)


if __name__ == '__main__':
    main()
