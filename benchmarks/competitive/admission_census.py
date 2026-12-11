"""Join stock exclusive CPU hotspots to a separate Tier 3 diagnostic run."""

import argparse
from contextlib import nullcontext
import cProfile
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import random
import statistics
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
CASES = ('pygments', 'packaging', 'babel', 'openpyxl')
JACCARD = 'networkx_jaccard'
BASE = 'e80997b'


def pinned_text(path):
    return subprocess.check_output(['git', 'show', f'{BASE}:{path}'], cwd=ROOT).decode('utf-8')


def setup(case):
    if case == 'pygments':
        from pygments import highlight
        from pygments.formatters import HtmlFormatter
        from pygments.lexers import PythonLexer

        source = pinned_text('src/epona/tier3/lifter.py')[:15000]
        lexer, formatter = PythonLexer(), HtmlFormatter()
        return lambda: highlight(source, lexer, formatter), source, 8
    if case == 'packaging':
        from packaging.requirements import Requirement

        source = pinned_text('benchmarks/competitive/requirements-ethereum.txt')
        requirements = tuple(line for line in source.splitlines() if line and not line.startswith('#'))
        return lambda: tuple(str(Requirement(r)) for r in requirements), source, 16
    if case == 'babel':
        from babel.dates import format_datetime

        base = datetime(2024, 1, 1, tzinfo=timezone.utc)
        inputs = tuple((base + timedelta(hours=i * 193), locale) for i in range(48)
                       for locale in ('en_US', 'fr_FR', 'ar_EG'))
        return lambda: tuple(format_datetime(date, 'full', locale=locale) for date, locale in inputs), repr(inputs), 4
    if case == JACCARD:
        import networkx as nx

        graph = nx.les_miserables_graph()
        pairs = tuple(sorted(tuple(sorted(pair)) for pair in nx.non_edges(graph)))
        return lambda: tuple(nx.jaccard_coefficient(graph, pairs)), repr((list(graph.edges()), pairs)), 8

    from openpyxl import Workbook

    values = tuple((i, i % 29, str(i % 13), None, i % 2 == 0) for i in range(600))

    def workbook():
        book = Workbook()
        sheet = book.active
        for row in values:
            sheet.append(row)
        return tuple(sheet.values)

    return workbook, repr(values), 4


def digest(value):
    return hashlib.sha256(repr(value).encode()).hexdigest()


def collect(case):
    import epona
    import types

    fn, fixture, repeats = setup(case)
    expected = digest(fn())
    profile = cProfile.Profile(timer=time.process_time)
    profile.enable()
    for _ in range(repeats):
        observed = fn()
    profile.disable()
    assert digest(observed) == expected
    entries = profile.getstats()
    totals = Counter()
    records = []
    native_entries = []
    with epona.install(enable_zig_jit=False, admission_diagnostics=True, enable_prepared_sequences=True) as runtime:
        for _ in range(repeats):
            observed = fn()
        snapshot = runtime.stats()
        for entry in sorted(entries, key=lambda e: e.inlinetime, reverse=True):
            code = entry.code
            if type(code) is not types.CodeType:
                totals['native_or_builtin_profile_entry'] += entry.inlinetime
                native_entries.append(dict(name=code, calls=entry.callcount, exclusive_cpu_s=entry.inlinetime))
                continue
            state = runtime.tier3.admission(code)
            totals[state['stage']] += entry.inlinetime
            records.append(dict(filename=code.co_filename, qualname=code.co_qualname, line=code.co_firstlineno,
                                profiled_calls=entry.callcount, exclusive_cpu_s=entry.inlinetime,
                                inclusive_cpu_s=entry.totaltime, **state))
    assert digest(observed) == expected
    return dict(fixture_sha256=hashlib.sha256(fixture.encode()).hexdigest(), repeats=repeats, result_sha256=expected,
                exclusive_cpu_s_by_stage=dict(totals), functions=records[:100],
                native_or_builtin_entries=native_entries,
                all_profile_entries=len(entries), tier3_totals={k: v for k, v in snapshot['tier3'].items() if k != 'functions'})


def time_case(case, accelerated, repeat_scale):
    fn, fixture, repeats = setup(case)
    start = time.perf_counter_ns()
    if accelerated:
        import epona

        assert epona.HOOK_AVAILABLE and epona.CORE_AVAILABLE
        context = epona.install(enable_zig_jit=False, enable_disk_cache=False, enable_prepared_sequences=True)
    else:
        context = nullcontext(None)
    with context as runtime:
        install_ns = time.perf_counter_ns() - start
        start = time.perf_counter_ns()
        first = fn()
        first_ns = time.perf_counter_ns() - start
        for _ in range(repeats):
            result = fn()
        repeats *= repeat_scale
        before = epona.hook.get_stats() if runtime else {}
        cpu_start = time.process_time_ns()
        start = time.perf_counter_ns()
        for _ in range(repeats):
            result = fn()
        warm_ns = (time.perf_counter_ns() - start) / repeats
        warm_cpu_ns = (time.process_time_ns() - cpu_start) / repeats
        after = epona.hook.get_stats() if runtime else {}
        counters = {key: after.get(key, 0) - before.get(key, 0)
                    for key in ('native_hits', 'guard_fails', 'compile_triggers')}
    assert digest(first) == digest(result)
    peak_rss_bytes = None
    if sys.platform.startswith('linux'):
        import resource

        peak_rss_bytes = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * 1024
    return dict(repeats=repeats, install_ns=install_ns, first_ns=first_ns, warm_ns=warm_ns,
                warm_cpu_ns=warm_cpu_ns, peak_rss_bytes=peak_rss_bytes, **counters,
                fixture_sha256=hashlib.sha256(fixture.encode()).hexdigest(), result_sha256=digest(result))


def paired_timings(cases, baseline, candidate, blocks, cpu, repeat_scale):
    if cpu is not None:
        os.sched_setaffinity(0, {cpu})
    tasks = [(case, engine, source) for case in cases
             for engine, source in (('stock', ''), ('main', str(baseline.resolve())),
                                    ('candidate', str(candidate.resolve())))]
    rng = random.Random(7125)
    samples = []
    for block in range(blocks):
        rng.shuffle(tasks)
        for case, engine, source in tasks:
            env = dict(os.environ, PYTHONHASHSEED='0', PYTHONPATH=source)
            command = [sys.executable, __file__, '--worker', case, '--timing', engine,
                       '--repeat-scale', str(repeat_scale)]
            start = time.perf_counter_ns()
            data = subprocess.check_output(command, env=env, timeout=120)
            elapsed = time.perf_counter_ns() - start
            samples.append(dict(json.loads(data), case=case, engine=engine, block=block, process_ns=elapsed))
    summary = {}
    for case in cases:
        rows = [row for row in samples if row['case'] == case]
        for key in ('fixture_sha256', 'result_sha256'):
            assert len({row[key] for row in rows}) == 1, (case, key)
        summary[case] = {}
        for engine in ('stock', 'main', 'candidate'):
            group = [row for row in rows if row['engine'] == engine]
            medians = {key: statistics.median(row[key] for row in group)
                       for key in ('process_ns', 'install_ns', 'first_ns', 'warm_ns', 'warm_cpu_ns',
                                   'native_hits', 'guard_fails', 'compile_triggers')}
            if group[0]['peak_rss_bytes'] is not None:
                medians['peak_rss_bytes'] = statistics.median(row['peak_rss_bytes'] for row in group)
            summary[case][engine] = medians
    return dict(blocks=blocks, cpu=cpu, repeat_scale=repeat_scale, seed=7125, summary=summary, samples=samples)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=(*CASES, JACCARD))
    parser.add_argument('--worker', choices=(*CASES, JACCARD))
    parser.add_argument('--timing', choices=('stock', 'main', 'candidate'), help=argparse.SUPPRESS)
    parser.add_argument('--baseline-src', type=Path, help='Pair clean timings against a built main checkout')
    parser.add_argument('--candidate-src', type=Path, default=ROOT / 'src')
    parser.add_argument('--blocks', type=int, default=9)
    parser.add_argument('--repeat-scale', type=int, default=1)
    parser.add_argument('--cpu', type=int, help='Optional Linux CPU affinity for paired workers')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.worker:
        data = time_case(args.worker, args.timing != 'stock', args.repeat_scale) if args.timing else collect(args.worker)
        print(json.dumps(data))
    elif args.output:
        cases = (args.case,) if args.case else CASES
        dependencies = ('networkx',) if cases == (JACCARD,) else ('Pygments', 'packaging', 'Babel', 'openpyxl', 'et-xmlfile')
        pins = {name: version(name) for name in dependencies}
        if args.baseline_src:
            if min(args.blocks, args.repeat_scale) < 1 or (args.cpu is not None and not hasattr(os, 'sched_setaffinity')):
                parser.error('timings require positive blocks and repeat scale; CPU affinity is Linux only')
            data = paired_timings(cases, args.baseline_src, args.candidate_src, args.blocks, args.cpu, args.repeat_scale)
        else:
            env = dict(os.environ, PYTHONHASHSEED='0')
            data = {'workloads': {name: json.loads(subprocess.check_output(
                [sys.executable, __file__, '--worker', name], env=env)) for name in cases}}
        args.output.write_text(json.dumps(dict(base=BASE, python=sys.version, versions=pins, **data), indent=2) + '\n', encoding='utf-8')
    else:
        parser.error('supply --output')


if __name__ == '__main__':
    main()
