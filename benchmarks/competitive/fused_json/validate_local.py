"""Portable paired JSON validation; no external corpora or CPU-affinity requirement."""
import argparse
import hashlib
import importlib.metadata
import importlib.util
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import time
from collections import defaultdict
from types import FunctionType, SimpleNamespace

import regions

CASES = ('decode', 'tiny', 'total', 'squared_total', 'filtered_total', 'grouped_total', 'distances')
MATH = CASES[2:]
MODES = ('stock', 'release', 'candidate-off', 'decode', 'fused', 'orjson', 'fast',
         'manual-stock', 'manual-orjson', 'manual-fast')
clock = time.perf_counter_ns


def fixture(case, rows, queries):
    data = json.dumps([dict(value=i-2000, amount=i-2000, category=str(i%17),
                            active=bool(i%3)) for i in range(rows)])
    if case == 'tiny':
        return ('{"amount":12,"active":true}',)
    if case == 'grouped_total':
        return data, [str(i%19) for i in range(queries)]
    if case == 'distances':
        return data, [i-64 for i in range(queries)]
    return (data,)


def parser(name):
    if name == 'orjson':
        import orjson
        return orjson.loads
    if name == 'fast':
        import fastsimdjson
        return fastsimdjson.loads
    return json.loads


def manual_distance(data, centers, loads):
    records = loads(data)
    n = len(records)
    s1 = s2 = 0
    for row in records:
        x = row['value']
        s1 += x
        s2 += x*x
    return [s2-2*q*s1+n*q*q for q in centers]


def worker(case, mode, rows, queries, calls, diagnostic=False):
    t = clock()
    rt = None
    if mode in ('release', 'candidate-off', 'decode', 'fused'):
        import epona
        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE, 'Missing native extensions'
        rt = epona.install(enable_zig_jit=False, enable_disk_cache=False)
    install = clock()-t
    try:
        loads = parser(mode.removeprefix('manual-'))
        args = fixture(case, rows, queries)
        if mode.startswith('manual-'):
            fn = manual_distance
            args = (*args, loads)
        elif case in ('decode', 'tiny'):
            fn = loads
        else:
            fn = getattr(regions, case)
            if loads is not json.loads:
                fn = FunctionType(fn.__code__, dict(vars(regions), json=SimpleNamespace(loads=loads)))
        def stats():
            return epona.hook._json_stats() if rt and hasattr(epona.hook, '_json_stats') else {}
        before = stats()
        hook_before = dict(epona.hook.get_stats()) if diagnostic and rt else {}
        cpu = time.process_time_ns()
        t = clock()
        expected = fn(*args)
        first = clock()-t
        t = clock()
        call_ns = []
        if diagnostic:
            for _ in range(calls):
                tick = clock()
                result = fn(*args)
                call_ns.append(clock()-tick)
        else:
            for _ in range(calls):
                result = fn(*args)
        warm = (clock()-t)/calls
        cpu = time.process_time_ns()-cpu
        after = stats()
        hook_after = dict(epona.hook.get_stats()) if diagnostic and rt else {}
        assert result == expected
        native = {k: v-before.get(k, 0) for k, v in after.items()}
        code = getattr(fn, '__code__', None)
        hits = (epona.hook.code_stats(code) or {}).get('hits', 0) if rt and code else 0
        admission_ms = None
        if rt and code:
            name = f"{fn.__module__}.{fn.__qualname__}"
            records = [r.compile_ms for r in rt.telemetry.tier3_compilations if r.qualname == name]
            if records:
                admission_ms = sum(records)
        extra = {}
        if diagnostic:
            extra = dict(call_ns=call_ns, steady_ns=statistics.median(call_ns[len(call_ns)//2:]),
                         hook_delta={k: v-hook_before[k] for k, v in hook_after.items()
                                     if type(v) is int and type(hook_before.get(k)) is int})
            if rt:
                name = f"{fn.__module__}.{fn.__qualname__}"
                extra["target_records"] = [
                    dict(tier=r.tier, reason=r.reason, compile_ms=r.compile_ms)
                    for r in rt.telemetry.tier3_compilations if r.qualname == name]
                extra["target_code_stats"] = epona.hook.code_stats(code) if code else None
                extra["json_admission_profiles"] = [
                    r for r in (getattr(rt.tier3, "_json_admission_profiles", None) or [])
                    if r["qualname"] == name]
        return dict(case=case, mode=mode, first_ns=first, warm_ns=warm, cpu_ns=cpu,
                    admission_ms=admission_ms,
                    install_ns=install, calls=calls+1, input_bytes=len(args[0].encode()),
                    digest=hashlib.sha256(repr(result).encode()).hexdigest(), native=native,
                    hits=hits, python=sys.version.split()[0], machine=platform.machine(),
                    epona=importlib.metadata.version('epona') if rt else None, **extra)
    finally:
        if rt:
            rt.uninstall()


def clean_env(mode):
    env = dict(os.environ)
    env.pop('PYTHONPATH', None)
    env.pop('EPONA_JSON_PROFILE', None)
    env['PYTHONNOUSERSITE'] = '1'
    env['PYTHONHASHSEED'] = '42'
    env['EPONA_SIMD_JSON'] = {'decode': 'decode', 'fused': '1'}.get(mode, '')
    return env


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--worker', nargs=2, metavar=('CASE', 'MODE'))
    p.add_argument('--diagnostic', action='store_true',
                   help='Separate instrumented panel with per-call and admission-phase timings')
    p.add_argument('--release-python', type=Path)
    p.add_argument('--stock-only', action='store_true', help='Harness smoke test without Epona')
    p.add_argument('--blocks', type=int, default=7)
    p.add_argument('--rows', type=int, default=4096)
    p.add_argument('--queries', type=int, default=128)
    p.add_argument('--calls', type=int, default=4)
    p.add_argument('--output', type=Path, default=Path('validation-results'))
    p.add_argument('--cases', nargs='+', choices=CASES, default=list(CASES))
    p.add_argument('--modes', nargs='+', choices=MODES,
                   help='Select modes; stock required, unavailable optional parsers omitted')
    args = p.parse_args()
    if min(args.blocks, args.rows, args.queries, args.calls) < 1:
        p.error('all numeric options must be positive')
    if args.worker:
        print(json.dumps(worker(*args.worker, args.rows, args.queries, args.calls, args.diagnostic)))
        return
    if not args.stock_only and not args.release_python:
        p.error('--release-python is required (or use --stock-only for harness smoke testing)')
    args.output.mkdir(parents=True, exist_ok=True)
    modes = ['stock'] if args.stock_only else list(MODES[:5])
    for mode, module in [('orjson', 'orjson'), ('fast', 'fastsimdjson')]:
        if importlib.util.find_spec(module):
            modes.extend((mode, 'manual-'+mode))
    modes.append('manual-stock')
    if args.modes:
        if 'stock' not in args.modes:
            p.error('--modes must include stock for paired comparisons')
        modes = [mode for mode in modes if mode in args.modes]
    metadata = dict(diagnostic=args.diagnostic, cases=args.cases, requested_modes=args.modes, python=sys.version, platform=platform.platform(), machine=platform.machine(),
                    blocks=args.blocks, rows=args.rows, queries=args.queries, calls=args.calls,
                    modes=modes, packages={name: importlib.metadata.version(name) for name in ('orjson', 'fastsimdjson')
                                           if importlib.util.find_spec(name)})
    (args.output/'environment.json').write_text(json.dumps(metadata, indent=2)+'\n')
    jobs = [(case, mode) for case in args.cases for mode in modes
            if not mode.startswith('manual-') or case == 'distances']
    rng = random.Random(904)
    samples = defaultdict(dict)
    failures = []
    with (args.output/'samples.jsonl').open('w') as log:
        for block in range(args.blocks):
            rng.shuffle(jobs)
            for case, mode in jobs:
                executable = str(args.release_python.absolute()) if mode == 'release' else sys.executable
                t = clock()
                try:
                    command = [executable, str(Path(__file__).resolve()), '--worker', case, mode,
                               '--rows', str(args.rows), '--queries', str(args.queries),
                               '--calls', str(args.calls)]
                    env = clean_env(mode)
                    if args.diagnostic:
                        command.append('--diagnostic')
                        if mode == 'fused':
                            env['EPONA_JSON_PROFILE'] = '1'
                    proc = subprocess.run(command, env=env, capture_output=True, text=True,
                                          timeout=180, check=True)
                    row = json.loads(proc.stdout.splitlines()[-1])
                    row.update(block=block, process_ns=clock()-t)
                    if row['python'] != sys.version.split()[0] or row['machine'] != platform.machine():
                        raise ValueError('Interpreter version or architecture mismatch')
                    samples[(case, mode)][block] = row
                except (subprocess.SubprocessError, ValueError, IndexError) as exc:
                    row = dict(case=case, mode=mode, block=block, error=str(exc),
                               stderr=str(getattr(exc, 'stderr', ''))[-4000:])
                    failures.append(row)
                print(json.dumps(row), file=log, flush=True)
            print(f'block {block+1}/{args.blocks}: {len(failures)} worker errors', flush=True)
    summary = {}
    for (case, mode), by_block in sorted(samples.items()):
        base = samples.get((case, 'stock'), {})
        paired = [(base[b], r) for b, r in by_block.items() if b in base]
        if len(paired) != args.blocks or any(a['digest'] != r['digest'] for a,r in paired):
            failures.append(dict(case=case, mode=mode, error='Missing pairs or digest mismatch'))
        if not paired:
            continue
        if not args.stock_only and args.rows == 4096 and args.queries == 128:
            for _, r in paired:
                expected = 'projected' if mode == 'fused' and case in MATH else 'materialized' if mode in ('decode','fused') and case == 'decode' else None
                if expected and r['native'].get(expected, 0) != r['calls']:
                    failures.append(dict(case=case, mode=mode, block=r['block'], error=f'Expected {expected} hits', native=r['native']))
                if mode == 'fused' and case in MATH and (r['native'].get('materialized', 0) or r['hits'] != r['calls']):
                    failures.append(dict(case=case, mode=mode, block=r['block'], error='Expected complete native region without materialization'))
        admission = [r['admission_ms'] for _,r in paired if r['admission_ms'] is not None]
        summary.setdefault(case, {})[mode] = dict(
            admission_ms=statistics.median(admission) if admission else None,
            pairs=len(paired), warm_ns=statistics.median(r['warm_ns'] for _,r in paired),
            first_ns=statistics.median(r['first_ns'] for _,r in paired),
            process_ns=statistics.median(r['process_ns'] for _,r in paired),
            warm_speedup=statistics.median(a['warm_ns']/r['warm_ns'] for a,r in paired),
            process_speedup=statistics.median(a['process_ns']/r['process_ns'] for a,r in paired),
            projected=sum(r['native'].get('projected',0) for _,r in paired),
            materialized=sum(r['native'].get('materialized',0) for _,r in paired))
        if args.diagnostic:
            summary[case][mode].update(
                steady_ns=statistics.median(r['steady_ns'] for _,r in paired),
                steady_speedup=statistics.median(a['steady_ns']/r['steady_ns'] for a,r in paired))
    (args.output/'summary.json').write_text(json.dumps(dict(summary=summary, failures=failures), indent=2)+'\n')
    print(json.dumps(dict(summary=summary, failures=failures), indent=2))
    raise SystemExit(bool(failures))


if __name__ == '__main__':
    main()
