"""Join stock exclusive CPU hotspots to a separate Tier 3 diagnostic run."""

import argparse
import cProfile
from collections import Counter
from datetime import datetime, timedelta, timezone
import hashlib
from importlib.metadata import version
import json
import os
from pathlib import Path
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
CASES = ('pygments', 'packaging', 'babel', 'openpyxl')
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
    with epona.install(enable_zig_jit=False, admission_diagnostics=True, enable_prepared_sequences=True) as runtime:
        for _ in range(repeats):
            observed = fn()
        snapshot = runtime.stats()
        for entry in sorted(entries, key=lambda e: e.inlinetime, reverse=True):
            code = entry.code
            if type(code) is not types.CodeType:
                totals['native_or_builtin_profile_entry'] += entry.inlinetime
                continue
            state = runtime.tier3.admission(code)
            totals[state['stage']] += entry.inlinetime
            records.append(dict(filename=code.co_filename, qualname=code.co_qualname, line=code.co_firstlineno,
                                profiled_calls=entry.callcount, exclusive_cpu_s=entry.inlinetime,
                                inclusive_cpu_s=entry.totaltime, **state))
    assert digest(observed) == expected
    return dict(fixture_sha256=hashlib.sha256(fixture.encode()).hexdigest(), repeats=repeats, result_sha256=expected,
                exclusive_cpu_s_by_stage=dict(totals), functions=records[:100],
                all_profile_entries=len(entries), tier3_totals={k: v for k, v in snapshot['tier3'].items() if k != 'functions'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', choices=CASES)
    parser.add_argument('--worker', choices=CASES)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.worker:
        print(json.dumps(collect(args.worker)))
    elif args.output:
        cases = (args.case,) if args.case else CASES
        env = dict(os.environ, PYTHONHASHSEED='0')
        rows = {name: json.loads(subprocess.check_output([sys.executable, __file__, '--worker', name], env=env))
                for name in cases}
        pins = {name: version(name) for name in ('Pygments', 'packaging', 'Babel', 'openpyxl', 'et-xmlfile')}
        args.output.write_text(json.dumps(dict(base=BASE, python=sys.version, versions=pins, workloads=rows), indent=2) + '\n')
    else:
        parser.error('supply --output')


if __name__ == '__main__':
    main()
