"""Alternating same-process CPU probe for noisy unsupported workloads."""
import json
import statistics
import subprocess
import sys
import time

import qualify  # Adds the shared frozen fixture directories to sys.path.

CASES = ('batches', 'service', 'settings', 'packaging', 'polars', 'pyperf_deltablue', 'pydantic')


def run(case):
    from holdout import HOLDOUT
    if case in HOLDOUT:
        from holdout import setup
    else:
        from portfolio import setup
    import epona

    fn, args = setup(case)
    ref = fn(*args)
    clock = time.process_time_ns
    before = clock()
    for _ in range(10):
        fn(*args)
    n = max(4, min(500, round(300_000_000 / (clock() - before))))
    samples = []
    for block in range(9):
        row = {}
        for active in (block % 2, 1 - block % 2):
            if active:
                rt = epona.install()
            try:
                for _ in range(20):
                    fn(*args)
                if active:
                    hits = rt.stats()['summary']['total_native_hits']
                start = clock()
                for _ in range(n):
                    result = fn(*args)
                row['on' if active else 'off'] = (clock() - start) / n
                if active:
                    row['hits'] = rt.stats()['summary']['total_native_hits'] - hits
                if case == 'polars':
                    from measure import _polars_semantic
                    assert _polars_semantic(ref, result)['semantic_parity']
                else:
                    assert repr(result) == repr(ref)
            finally:
                if active:
                    epona.uninstall()
        samples.append(row)
    print(json.dumps(dict(case=case, calls=n, samples=samples,
                          cpu_ratio=statistics.median(s['off']/s['on'] for s in samples))))


if __name__ == '__main__':
    if len(sys.argv) == 2:
        run(sys.argv[1])
    else:
        for case in CASES:
            subprocess.run([sys.executable, __file__, case], check=True)
