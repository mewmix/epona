"""Paired fresh processes for the merged main checkpoint. Set W as in frontier."""
import argparse
import json
import os
from pathlib import Path
import random
import tempfile

GENERAL = 'spectral_norm richards deltablue nbody django_template json_loads float nqueens'.split()
APE = ['ape-script', 'ape-foundry', 'crypto']
MODES = ['stock', 'pre', 'cinder', 'pypy']


def collect(group, blocks):
    import bench
    import official

    os.sched_setaffinity(0, {int(os.environ.get('CPU', '1'))})
    os.environ['WARMUPS'] = '5'
    rng = random.Random(2887)
    panels, engines, cohort = {
        'general': (GENERAL, MODES, 'c14'),
        'ape': (APE, MODES[:3], 'ape-c14'),
        'crypto12': (['crypto'], MODES[:2], 'ape'),
    }[group]
    specs = dict(official.definitions()) if group == 'general' else {}
    for block in range(blocks):
        tasks = list(panels)
        rng.shuffle(tasks)
        for task in tasks:
            modes = list(engines)
            rng.shuffle(modes)
            for mode in modes:
                with tempfile.TemporaryDirectory(dir=bench.W) as tmp:
                    if group == 'general':
                        row = official.worker(task, specs[task], cohort, mode, block, Path(tmp))
                    else:
                        row = bench.execute(task, cohort, mode, block, Path(tmp))
                    print(json.dumps(row), flush=True)
                    if row.get('exit') != 0 or 'error' in row or 'log' in row:
                        raise ValueError(f'failed {task} {mode} block {block}')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('group', choices=['general', 'ape', 'crypto12'])
    parser.add_argument('--blocks', type=int, default=5)
    args = parser.parse_args()
    collect(args.group, args.blocks)
