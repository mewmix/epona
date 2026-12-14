"""Randomized fresh processes using the frozen fixtures and public installation."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import random
import resource
import subprocess
import sys
import time
import tempfile

HERE = Path(__file__).resolve().parent
COMP = HERE.parent
sys.path.insert(0, str(COMP / 'coverage'))
sys.path.insert(0, str(COMP))
clock = time.perf_counter_ns


def cases():
    from portfolio import PYTHON, LIBRARIES, CONTROLS
    from holdout import HOLDOUT
    from semantic.portfolio import build_portfolio
    from frontier.mathematical_runtime import PANELS

    for name in PYTHON + LIBRARIES + CONTROLS:
        calls = 100 if name.startswith('ethereum-') else 20 if name in PYTHON[:8] else 3
        yield 'independent' if name in PYTHON + LIBRARIES else 'controls', name, calls
    for name in HOLDOUT:
        yield 'holdout', name, 50
    profile = json.loads((COMP / 'semantic/stock_profile.json').read_text())
    ms = {w['name']: w['stock_median_ms'] for w in profile['workloads_ranked']}
    for case in build_portfolio():
        yield 'semantic', case.name, max(5, min(250, round(150 / ms[case.name])))
    for panel in ('controls', 'scan', 'conv'):
        for name in PANELS[panel].split():
            yield 'math', name, 0


def math_fixture(name):
    from frontier import coverage_qualify, ntt_e2e_qualify
    if name not in ('poly_mul', 'correlate_full', 'sympy_conv_int'):
        return coverage_qualify.scan_fixture(name)
    if name == 'sympy_conv_int':
        from sympy.discrete.convolutions import convolution_int as fn
        n = 4096
    else:
        fn, n = getattr(ntt_e2e_qualify, name), 2048
    rng = random.Random(2887 + n)
    return fn, tuple([rng.randint(-1000, 1000) for _ in range(n)] for _ in range(2)), 3


def worker(mode, suite, name, calls, diagnostic):
    if suite == 'semantic':
        from semantic.portfolio import build_portfolio
        fn, targets = next(c for c in build_portfolio() if c.name == name).make_runner()
        args = ()
    elif suite != 'math':
        from portfolio import setup
    rt = None
    start = clock()
    if mode != 'stock':
        import epona
        assert epona.CORE_AVAILABLE and epona.HOOK_AVAILABLE
        rt = epona.install(telemetry_level=3) if diagnostic else epona.install()
    install_ns = clock() - start
    if suite == 'math':
        fn, args, reps = math_fixture(name)
        calls = reps - 1
    elif suite != 'semantic':
        if suite == 'holdout':
            from holdout import setup
        fn, args = setup(name)

    def counts():
        if not rt:
            return 0, 0, 0
        stats = rt.stats()
        ns = 0
        if diagnostic:
            codes = list(rt.tier3._specialized_codes.values())
            ns = sum((epona.hook.code_stats(c) or {}).get('total_native_ns', 0) for c in codes)
        hits = stats['summary']['total_native_hits']
        if suite == 'semantic':
            hits = sum((epona.hook.code_stats(f.__code__) or {}).get('hits', 0) for f in targets)
        return hits, stats['tier3']['total_compile_ms'], ns

    start = clock()
    first = fn(*args)
    first_ns = clock() - start
    warmup = {'semantic': 1, 'math': 0}.get(suite, 5)
    if os.getenv('QUALIFY_STEADY'):
        warmup, calls = 25, max(100, calls)
    for _ in range(warmup):
        fn(*args)
    before = counts()
    cpu = time.process_time_ns()
    start = clock()
    for _ in range(calls):
        last = fn(*args)
    warm_ns = (clock() - start) / calls
    cpu_ns = (time.process_time_ns() - cpu) / calls
    hits, compile_ms, ns = counts()
    profile = {}
    if library := os.getenv('QUALIFY_SAMPLER'):
        from cpu import sample
        profile = sample(library, fn, args)
    if rt:
        rt.uninstall()

    def digest(value):
        return hashlib.sha256(repr(value).encode()).hexdigest()

    row = dict(**profile, install_ns=install_ns, calls=calls, first_ns=first_ns, warm_ns=warm_ns,
               cpu_ns=cpu_ns, hits=hits, warm_hits=hits-before[0], compile_ms=compile_ms,
               tier3_ns=(ns-before[2])/calls if diagnostic else None,
               first=digest(first), last=digest(last),
               rss_kib=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    if name == 'polars':
        from measure import _polars_semantic
        check = _polars_semantic(first, last)
        row.update(parity=check['semantic_parity'], max_err=check['polars_max_err'])
    return row


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--worker', nargs=4)
    p.add_argument('--blocks', type=int, default=3)
    p.add_argument('--diagnostic', action='store_true')
    p.add_argument('--modes', nargs='+', default=['stock', 'main', 'gen', 'front', 'candidate'])
    p.add_argument('--root', type=Path, default=Path('/tmp'))
    p.add_argument('--only', nargs='+')
    args = p.parse_args()
    if args.worker:
        mode, suite, name, calls = args.worker
        print(json.dumps(worker(mode, suite, name, int(calls), args.diagnostic)))
        return
    cache = tempfile.TemporaryDirectory()
    rng = random.Random(3024)
    for block in range(args.blocks):
        tasks = list(cases())
        rng.shuffle(tasks)
        for suite, name, calls in tasks:
            if args.only and name not in args.only and suite not in args.only:
                continue
            modes = list(args.modes)
            rng.shuffle(modes)
            for mode in modes:
                path = '' if mode in ('stock', 'candidate') else str(args.root / mode / 'src')
                env = dict(os.environ, PYTHONPATH=path, PYTHONHASHSEED='0',
                           EPONA_CACHE_DIR=f'{cache.name}/{mode}-{name}-{block}',
                           OPENBLAS_NUM_THREADS='1', POLARS_MAX_THREADS='1')
                command = [sys.executable, __file__, '--worker', mode, suite, name, str(calls)]
                if args.diagnostic:
                    command.append('--diagnostic')
                start = clock()
                result = subprocess.run(command, env=env, text=True, capture_output=True, timeout=180)
                elapsed = clock() - start
                if result.returncode:
                    row = dict(error=result.stderr[-1500:], status=result.returncode)
                else:
                    row = json.loads(result.stdout.splitlines()[-1])
                row.update(mode=mode, suite=suite, case=name, block=block,
                           diagnostic=args.diagnostic, process_ns=elapsed)
                print(json.dumps(row), flush=True)


if __name__ == '__main__':
    main()
