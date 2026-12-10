"""Interleaved fresh-process benchmarks for the frontier VM and one candidate."""

import argparse
from functools import partial
import hashlib
import json
import math
import os
from pathlib import Path
import random
import resource
import statistics
import subprocess
import sys
import time

from workloads import CONTROLS, EVOLUTION_CASES, VM_CASES, setup


PREPARED = ('prepare-control', 'prepare-once')
EPONA_ENGINES = ('frontier', 'separate', 'candidate', 'strength', 'newton', 'integrated_newton',
                 'integrated_prepared', *PREPARED)


def call(fn, inputs):
    cpu = time.process_time_ns()
    clock = time.perf_counter_ns()
    result = fn(*inputs)
    return result, time.perf_counter_ns() - clock, time.process_time_ns() - cpu


def signature(value):
    number = value if isinstance(value, float) else None
    return hashlib.sha256(repr(value).encode()).hexdigest(), number


def native_spectral_reference():
    import ctypes

    array_type = ctypes.c_double * 130
    library = ctypes.CDLL(os.environ['EPONA_SPECTRAL_REFERENCE'])
    run = library.epona_spectral_norm
    run.argtypes = (ctypes.POINTER(array_type),)
    run.restype = None

    def evaluate():
        output = array_type()
        run(ctypes.byref(output))
        return sum(output)

    return evaluate


def worker(engine, case):
    started = time.perf_counter_ns()
    fn, args, small, targets, repeats = setup(case)
    rt = None
    prepared = None
    custom = engine in ('zig', 'numba', 'cython')
    if engine in EPONA_ENGINES:
        import epona

        if engine == 'separate':
            from epona.tier3 import vm_compiler

            vm_compiler.compile_ir_to_vm_capsule = partial(vm_compiler.compile_ir_to_vm_capsule, coalesce=False)
        elif engine in ('strength', 'newton'):
            from epona.tier3 import vm_compiler
            if engine == 'strength':
                from strength_reduction import reduce_triangular as transform
            else:
                from epona.tier3.scalar_evolution import reduce_evolution as transform

            compile_vm = vm_compiler.compile_ir_to_vm_capsule

            def compile_with_strength_reduction(ir):
                transform(ir)
                return compile_vm(ir)

            vm_compiler.compile_ir_to_vm_capsule = compile_with_strength_reduction
        elif engine in PREPARED:
            if case != 'spectral_norm':
                raise ValueError('The prepared-map pilot only has a spectral-norm workload adapter')
            from prepared_dispatch import PreparedDispatch

            namespace = targets[0].__globals__
            prepared = PreparedDispatch(namespace['eval_times_u'], targets, engine == 'prepare-once')
            namespace['eval_times_u'] = prepared
        rt = epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False,
                           enable_ir_vm=True, enable_scalar_evolution=engine in ('integrated_newton', 'integrated_prepared'),
                           enable_prepared_sequences=engine == 'integrated_prepared',
                           loop_threshold=2, hot_threshold=4)
    elif engine == 'zig' and case == 'spectral_norm' and 'EPONA_SPECTRAL_REFERENCE' in os.environ:
        fn = native_spectral_reference()
    elif custom:
        from specialized import specialized

        fn = specialized(engine, case, fn)
    _, first_wall, first_cpu = call(fn, args)
    warmups = [call(fn, args if small is None else small)[1] for _ in range(4)]
    hits_before = rt.stats()['tier3']['native_hits'] if rt else 0
    batches_before, rows_before, unboxed_before = (prepared.batches, prepared.rows, prepared.unboxed) if prepared else (0, 0, 0)
    if engine == 'integrated_prepared':
        batches_before, rows_before = epona.core.prepared_counts()
    cpu = time.process_time_ns()
    wall = time.perf_counter_ns()
    result = None
    for _ in range(repeats):
        result = fn(*args)
    warm_wall, warm_cpu = time.perf_counter_ns() - wall, time.process_time_ns() - cpu
    ready = time.perf_counter_ns() - started
    rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    metadata = rt.stats()['tier3'] if rt else {}
    assert not metadata.get('zig_compiled', 0)
    digest, numeric = signature(result)
    batches, rows, unboxed = (prepared.batches, prepared.rows, prepared.unboxed) if prepared else (0, 0, 0)
    if engine == 'integrated_prepared':
        batches, rows = epona.core.prepared_counts()
        unboxed, unboxed_before = rows, rows_before
    hits = {target.__qualname__: (epona.hook.code_stats(target.__code__) or {}).get('hits', 0)
            for target in targets} if rt else {}
    return dict(first_wall_ns=first_wall, first_cpu_ns=first_cpu, warmups_ns=warmups,
                warm_wall_ns=warm_wall, warm_cpu_ns=warm_cpu, warm_calls=repeats, ready_ns=ready,
                peak_rss_kib=rss, warm_native_hits=metadata.get('native_hits', 0) - hits_before,
                vm_compiled=metadata.get('vm_compiled', 0),
                compile_ms=metadata.get('total_compile_ms', 0),
                native_coverage=metadata.get('native_coverage', 0),
                prepared_batches=batches - batches_before,
                prepared_rows=rows - rows_before,
                prepared_unboxed=unboxed - unboxed_before,
                functions=[f for f in metadata.get('functions', ()) if f['tier'] != 'rejected'],
                target_hits=hits, result_sha256=digest, numeric_result=numeric)


def equivalent(reference, actual):
    if reference['result_sha256'] == actual['result_sha256']:
        return True
    # Native and stock CPython must agree bit-for-bit. PyPy's sum uses the
    # CPython 3.11 algorithm while this baseline uses 3.12 compensated sum.
    return (actual['engine'] == 'pypy' and reference['numeric_result'] is not None
            and actual['numeric_result'] is not None
            and math.isclose(reference['numeric_result'], actual['numeric_result'], rel_tol=1e-13))


def run(args):
    os.sched_setaffinity(0, {args.cpu})
    rng = random.Random(753208)
    cases = args.case or list(VM_CASES + CONTROLS)
    modes = {}
    for definition in args.engine:
        label, path = definition.split('=', 1)
        interpreter, _, search_path = path.partition(',')
        env = dict(os.environ, PYTHONHASHSEED='0')
        env.pop('PYTHONPATH', None)
        if search_path:
            env['PYTHONPATH'] = search_path
        if label in EPONA_ENGINES:
            env['PATH'] = '/nonexistent'
        modes[label] = (interpreter, env)
    versions = {mode: subprocess.check_output([py, '-VV'], env=env, text=True).strip()
                for mode, (py, env) in modes.items()}
    jobs = [(case, mode) for case in cases for mode in modes]
    results, errors = [], []
    for block in range(args.samples):
        rng.shuffle(jobs)
        for case, mode in jobs:
            py, env = modes[mode]
            command = [py, __file__, '--worker', mode, case]
            meta = dict(case=case, engine=mode, block=block)
            start = time.perf_counter_ns()
            try:
                proc = subprocess.run(command, env=env, capture_output=True, text=True, timeout=180)
            except subprocess.TimeoutExpired:
                errors.append(dict(meta, error='worker timeout'))
                continue
            elapsed = time.perf_counter_ns() - start
            if proc.returncode:
                errors.append(dict(meta, error=proc.stderr, returncode=proc.returncode))
            else:
                results.append(dict(meta, process_ns=elapsed, **json.loads(proc.stdout)))
    for case in cases:
        matched = [r for r in results if r['case'] == case]
        base = next((r for r in matched if r['engine'] == 'stock'), None)
        if base:
            for r in matched:
                if not equivalent(base, r):
                    errors.append(dict(case=case, engine=r['engine'], block=r['block'], error='result mismatch'))
    rows = []
    for case in cases:
        for mode in modes:
            r = [s for s in results if s['case'] == case and s['engine'] == mode]
            if r:
                rows.append(dict(case=case, engine=mode,
                                 warm_ms=statistics.median(s['warm_wall_ns'] / s['warm_calls'] for s in r) / 1e6,
                                 warm_cpu_ms=statistics.median(s['warm_cpu_ns'] / s['warm_calls'] for s in r) / 1e6,
                                 first_ms=statistics.median(s['first_wall_ns'] for s in r) / 1e6,
                                 process_ms=statistics.median(s['process_ns'] for s in r) / 1e6,
                                 compile_ms=statistics.median(s['compile_ms'] for s in r)))
    args.output.write_text(json.dumps(dict(versions=versions, cpu=args.cpu, samples=results, summary=rows, errors=errors), indent=2) + '\n')


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--engine', action='append')
    p.add_argument('--case', action='append', choices=VM_CASES + CONTROLS + EVOLUTION_CASES)
    p.add_argument('--samples', type=int, default=5)
    p.add_argument('--cpu', type=int, default=min(os.sched_getaffinity(0)))
    p.add_argument('--output', type=Path)
    p.add_argument('--worker', nargs=2)
    args = p.parse_args()
    if args.worker:
        print(json.dumps(worker(*args.worker)))
    elif args.engine and args.output and args.samples > 0:
        run(args)
    else:
        p.error('Specify engines, output and a positive sample count')


if __name__ == '__main__':
    main()
