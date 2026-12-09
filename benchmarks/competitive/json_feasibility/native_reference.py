"""Collect the Zig std.json native representation reference separately."""

import argparse
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import time

from workloads import document


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--executable', required=True)
    parser.add_argument('--fixture', action='append', required=True)
    parser.add_argument('--samples', type=int, default=5)
    parser.add_argument('--cpu', type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.sched_setaffinity(0, {args.cpu})
    rng = random.Random(478847)
    jobs = [(fixture, operation) for fixture in args.fixture for operation in ('decode', 'encode')]
    rows, parity = [], {}
    with tempfile.TemporaryDirectory(prefix='epona-zig-json-') as scratch:
        for fixture in args.fixture:
            text = document(fixture)
            path = Path(scratch) / f'{fixture}.json'
            path.write_text(text, encoding='utf-8')
            echo = subprocess.check_output([args.executable, 'echo', '1', str(path)])
            parity[fixture] = json.dumps(json.loads(echo)) == json.dumps(json.loads(text))
        for block in range(args.samples):
            rng.shuffle(jobs)
            for fixture, operation in jobs:
                count = 5000 if fixture == 'api' else 40
                started = time.perf_counter_ns()
                sample = json.loads(subprocess.check_output([
                    args.executable, operation, str(count), str(Path(scratch) / f'{fixture}.json'),
                ]))
                rows.append(dict(fixture=fixture, operation=operation, block=block, calls=count,
                                 process_ns=time.perf_counter_ns() - started, **sample))
    args.output.write_text(json.dumps({'engine': 'Zig std.json 0.14.1', 'materializes_python': False,
                                      'cpu': args.cpu, 'parity': parity, 'samples': rows}, indent=2) + '\n')


if __name__ == '__main__':
    main()
