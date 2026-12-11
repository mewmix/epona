"""Summarize randomized paired transparent samples without changing raw measurements."""

import argparse
import gzip
import json
from pathlib import Path
import random
import statistics


def paired_interval(values, rng):
    medians = sorted(statistics.median(rng.choices(values, k=len(values))) for _ in range(4000))
    return [medians[100], medians[3899]]


def summarize(measurements, candidate_engine='candidate', references=('stock', 'frontier', 'control')):
    if measurements['errors'] or measurements['mismatches']:
        raise ValueError('Paired summary requires successful workers and matching outputs')
    rng = random.Random(59064)
    groups = {}
    for sample in measurements['samples']:
        groups.setdefault(sample['case'], {}).setdefault(sample['engine'], {})[sample['block']] = sample
    report = {}
    for case, engines in groups.items():
        stats = {}
        for engine, blocks in engines.items():
            rows = tuple(blocks.values())
            stats[engine] = {
                'first_ms': statistics.median(r['first_ns'] for r in rows) / 1e6,
                'warm_ms': statistics.median(r['warm_ns'] / r['warm_calls'] for r in rows) / 1e6,
                'warm_cpu_ms': statistics.median(r['warm_cpu_ns'] / r['warm_calls'] for r in rows) / 1e6,
                'ready_ms': statistics.median(r['ready_ns'] for r in rows) / 1e6,
                'process_ms': statistics.median(r['process_ns'] for r in rows) / 1e6,
                'peak_rss_kib': statistics.median(r['peak_rss_kib'] for r in rows),
            }
            if all(r['bytes_per_call'] is not None for r in rows):
                stats[engine]['warm_mib_s'] = statistics.median(
                    r['bytes_per_call'] * r['warm_calls'] * 1e9 / (r['warm_ns'] * 2**20) for r in rows
                )
        candidate = engines[candidate_engine]
        paired = {}
        for base in references:
            reference = engines[base]
            if reference.keys() != candidate.keys():
                raise ValueError(f'Unpaired comparison for {case}')
            wall = [reference[b]['warm_ns'] / candidate[b]['warm_ns'] for b in sorted(candidate)]
            cpu = [reference[b]['warm_cpu_ns'] / candidate[b]['warm_cpu_ns'] for b in sorted(candidate)]
            full = [reference[b]['process_ns'] / candidate[b]['process_ns'] for b in sorted(candidate)]
            paired[base] = {'warm_speedup': statistics.median(wall), 'bootstrap_95pct': paired_interval(wall, rng),
                            'cpu_speedup': statistics.median(cpu), 'process_speedup': statistics.median(full)}
        report[case] = {'modes': stats, 'candidate_speedups': paired}
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('samples', type=Path)
    parser.add_argument('output', type=Path)
    parser.add_argument('--candidate', default='candidate')
    parser.add_argument('--reference', action='append')
    args = parser.parse_args()
    read = gzip.open if args.samples.suffix == '.gz' else open
    with read(args.samples, 'rt', encoding='utf-8') as raw:
        report = summarize(json.load(raw), args.candidate, args.reference or ('stock', 'frontier', 'control'))
    args.output.write_text(json.dumps(report, indent=2) + '\n')


if __name__ == '__main__':
    main()
