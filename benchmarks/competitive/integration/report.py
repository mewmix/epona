"""Validate the frozen matrix before producing reviewable performance tables."""
import csv
import gzip
import json
from pathlib import Path
from statistics import geometric_mean, median

from qualify import cases

HERE = Path(__file__).resolve().parent
ARMS = ('stock', 'main', 'gen', 'front', 'candidate')
CASES = [(s, c) for s, c, _ in cases()]


def read(filename, arms, blocks, names=None):
    with gzip.open(HERE / filename, 'rt') as stream:
        rows = list(map(json.loads, stream))
    data = {(r['case'], r['mode'], r['block']): r for r in rows}
    assert len(rows) == len(data)
    selected = names or [c for _, c in CASES]
    assert set(data) == {(c, a, b) for c in selected for a in arms for b in range(blocks)}
    for (case, arm, block), row in data.items():
        assert 'error' not in row, row
        if case == 'polars':
            assert row['parity'], row
        else:
            ref = timing[case, 'stock', 0] if 'stock' not in arms else data[case, 'stock', 0]
            assert (row['first'], row['last']) == (ref['first'], ref['last']), (case, arm, block)
    return data


def save(filename, rows):
    with (HERE / filename).open('w', newline='') as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]), lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({k: round(v, 6) if isinstance(v, float) else v for k, v in row.items()})


def stats(suite, case, arm):
    def value(key, mode=arm):
        return median(timing[case, mode, i][key] for i in range(3))

    metrics = ('install_ns', 'first_ns', 'warm_ns', 'cpu_ns', 'process_ns', 'compile_ms',
               'rss_kib', 'hits', 'warm_hits')
    r = dict(suite=suite, case=case, arm=arm, calls=value('calls'))
    r.update({key: value(key) for key in metrics})
    for phase in ('warm', 'process'):
        key = phase + '_ns'
        r[phase + '_speedup'] = value(key, 'stock') / value(key)
    r['stock_cpu_ms'] = value('cpu_ns', 'stock') * r['calls'] / 1e6
    r['profitable'] = int(r['warm_hits'] > 0 and min(r['warm_speedup'], r['process_speedup']) > 1)
    r['tier3_ns'] = r['core_cpu_ns'] = r['hook_cpu_ns'] = 0
    if arm != 'stock':
        r['tier3_ns'] = diagnostic[case, arm, 0]['tier3_ns']
        sample = profiles[case, arm, 0]
        for mod in ('core', 'hook'):
            r[mod + '_cpu_ns'] = (sample['profile_cpu_ns'] / sample['profile_calls']
                                  * sample[mod] / sample['samples'])
    return r


def group(suite, arm, rows):
    subset = [r for r in rows if r['arm'] == arm and
              (r['suite'] == suite or (suite == 'original' and r['suite'] in ('controls', 'independent'))
               or (suite == 'ethereum' and r['case'].startswith('ethereum-')))]
    hits = [r for r in subset if r['warm_hits']]
    total = sum(r['stock_cpu_ms'] for r in subset)
    row = dict(suite=suite, arm=arm, n=len(subset))
    for key in ('warm_speedup', 'process_speedup'):
        row[key] = geometric_mean(r[key] for r in subset)
    row.update(hit_cases=len(hits), profitable=sum(r['profitable'] for r in subset),
               stock_cpu_ms=total, hit_stock_cpu_ms=sum(r['stock_cpu_ms'] for r in hits),
               hit_stock_pct=100*sum(r['stock_cpu_ms'] for r in hits)/total)
    for key in ('core_cpu_ns', 'hook_cpu_ns', 'tier3_ns'):
        row[key[:-2]+'ms'] = sum(r['calls']*r[key] for r in subset)/1e6
    for key in ('first_ns', 'install_ns', 'rss_kib', 'compile_ms'):
        row['median_' + key] = median(r[key] for r in subset)
    row['max_compile_ms'] = max(r['compile_ms'] for r in subset)
    return row


if __name__ == '__main__':
    timing = read('timing.jsonl.gz', ARMS, 3)
    diagnostic = read('diagnostic.jsonl.gz', ARMS[1:], 1)
    profiles = read('profiles.jsonl.gz', ARMS[1:], 1)
    read('initial.jsonl.gz', ARMS, 3)
    read('initial_diagnostic.jsonl.gz', ARMS[1:], 1)
    with_zig = read('withzig.jsonl.gz', ARMS, 1)
    save('withzig.csv', [dict(suite=s, case=c, arm=a,
                               warm_speedup=with_zig[c, 'stock', 0]['warm_ns'] / with_zig[c, a, 0]['warm_ns'],
                               process_speedup=with_zig[c, 'stock', 0]['process_ns'] / with_zig[c, a, 0]['process_ns'],
                               **{k: with_zig[c, a, 0][k] for k in
                                  ('first_ns', 'compile_ms', 'rss_kib', 'warm_hits', 'cpu_ns')})
                         for s, c in CASES for a in ARMS])
    read('follow.jsonl.gz', ('stock', 'candidate'), 5,
         'fin_rolling_max sci_spatial_2d ml_window_sum text_edit_distance text_dna_hamming'.split())
    read('steady.jsonl.gz', ('stock', 'main', 'candidate'), 3,
         ('settings service shipping rules batches packaging stocktake polars ethereum-eth-abi '
          'ethereum-keccak unsupported_ast_eval unsupported_float_strict').split())
    read('controls.jsonl.gz', ('main', 'candidate'), 3,
         ('jinja django_template ethereum-checksum ethereum-rlp graph_overlap_control prefix_sum '
          'fused_filter_map range_mins poly_mul chain_gas_prefix ml_kmeans_dists').split())
    rows = [stats(s, c, a) for s, c in CASES for a in ARMS]
    save('workloads.csv', rows)
    panels = ('original', 'independent', 'controls', 'ethereum', 'holdout', 'semantic', 'math')
    save('panels.csv', [group(s, a, rows) for s in panels for a in ARMS])
