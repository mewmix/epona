"""Pair branch-baseline and candidate controls in fresh interpreter processes."""

import argparse
import json
import os
import platform
import statistics
import subprocess
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]

WORKER = """
import json, time

start = time.perf_counter_ns()
import epona
imported = time.perf_counter_ns()
runtime = epona.install(enable_zig_jit=False, enable_disk_cache=False)
installed = time.perf_counter_ns()

def unsupported_format(owner, value):
    return f'{owner}:{value}'

def unsupported_dict(values, key):
    return values.get(key)

data = {'key': 11}
assert unsupported_format('set', 11) == 'set:11' and unsupported_dict(data, 'key') == 11
functions = [(unsupported_format, 'set', 11), (unsupported_dict, data, 'key')]
times = {}
for fn, a, b in functions:
    for _ in range(20):
        fn(a, b)
    before = time.perf_counter_ns()
    for _ in range(100_000):
        fn(a, b)
    times[fn.__name__] = (time.perf_counter_ns() - before) / 100_000
    assert (epona.hook.code_stats(fn.__code__) or {}).get('hits', 0) == 0
print(json.dumps(dict(import_ms=(imported-start)/1e6, install_ms=(installed-imported)/1e6, **times)))
"""

LIFECYCLE = """
import json
from empirical_harness import _measure_compile_lifecycle
print(json.dumps(_measure_compile_lifecycle()))
"""


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--baseline-src', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=7)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    paths = dict(baseline=args.baseline_src.resolve(), candidate=ROOT / 'src')

    def child(script, source):
        pythonpath = os.pathsep.join((str(source), str(ROOT / 'benchmarks')))
        env = dict(os.environ, PYTHONPATH=pythonpath, PYTHONHASHSEED='1729')
        return json.loads(subprocess.check_output([sys.executable, '-c', script], env=env, text=True))

    samples = {mode: [] for mode in paths}
    for i in range(args.repeats):
        for mode in (list(paths) if i % 2 == 0 else list(reversed(paths))):
            samples[mode].append(child(WORKER, paths[mode]))
    medians = {mode: {key: statistics.median(row[key] for row in rows) for key in rows[0]}
               for mode, rows in samples.items()}
    report = dict(machine=platform.machine(), python=sys.version, paired_samples=samples, medians=medians,
                  candidate_lifecycle=child(LIFECYCLE, paths['candidate']))
    output = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(output)
    print(output, end='')


if __name__ == '__main__':
    main()
