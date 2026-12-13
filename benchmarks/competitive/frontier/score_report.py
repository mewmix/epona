"""Verify raw rows before generating the merged checkpoint tables."""
import gzip
import json
from pathlib import Path
from statistics import geometric_mean, median

from merged_score import GENERAL, APE, MODES

ROOT = Path(__file__).resolve().parents[1] / 'results/merged-score'
BLOCKS = range(5)


def load(name, tasks, modes):
    with gzip.open(ROOT / (name + '.jsonl.gz'), 'rt') as f:
        rows = list(map(json.loads, f))
    data = {(r['panel'], r['mode'], r['block']): r for r in rows}
    assert len(rows) == len(data) == len(tasks)*len(modes)*len(BLOCKS)
    for task in tasks:
        for mode in modes:
            for block in BLOCKS:
                r = data[task, mode, block]
                assert r['exit'] == 0 and not {'error', 'log'}.intersection(r)
                if mode == 'pre':
                    assert r['stats']['tier3']['eval_calls'] > 0
                if mode == 'cinder':
                    assert r['stats']['enabled'] and r['stats']['compiled'] > 0
                if name == 'general':
                    assert r['actual'] == task and len(r['run']['warmups']) == 5
    return data


def ethereum(data, missing):
    cases = [r['cases'] for r in data.values() if r['panel'] == 'crypto']
    names = list(cases[0])
    assert len(names) == 17
    for case in cases:
        assert list(case) == names
        assert {k for k in names if 'error' in case[k]} == missing
    for k in names:
        if k in missing:
            continue
        assert len({case[k][phase]['digest'] for case in cases for phase in ('first', 'warm')}) == 1
        assert len({case[k]['warm']['calls'] for case in cases}) == 1
        for (panel, mode, block), r in list(data.items()):
            if panel == 'crypto':
                data[k, mode, block] = r['cases'][k]['warm']
    return [k for k in names if k not in missing]


def table(title, data, panels, modes, metric):
    print(f'\n## {title}\n')
    print('| Task | Stock ms |', ' | '.join(modes[1:]), '|')
    print('|---|---:|' + '---:|' * (len(modes)-1))
    scores = {m: [] for m in modes[1:]}
    for task in panels:
        def values(mode):
            return [data[task, mode, i][metric] for i in BLOCKS]
        baseline = values('stock')
        print(f'| {task} | {1000*median(baseline):.4f} |', end='')
        for mode in scores:
            ratios = [s/t for s, t in zip(baseline, values(mode))]
            score = median(ratios)
            scores[mode].append(score)
            print(f' {score:.3f} ({min(ratios):.2f}–{max(ratios):.2f}) |', end='')
        print()
    print('| **Score** | |', ' | '.join(f'{100*geometric_mean(v):.1f}' for v in scores.values()), '|')


def main():
    checks = list(map(json.loads, (ROOT / 'checks.jsonl').read_text().splitlines()))
    assert {r['mode'] for r in checks} == set(MODES)
    assert len({(r['html'], r['vectors']) for r in checks}) == 1
    data = load('general', GENERAL, MODES)
    ape = load('ape', APE, MODES[:3])
    crypto = load('crypto12', ['crypto'], MODES[:2])
    states = [r['state'] for r in ape.values() if r['panel'] != 'crypto']
    assert len({json.dumps(s['canonical'], sort_keys=True) for s in states}) == 1
    for panel in APE[:2]:
        for field in ['trace', 'gas', 'signed_bytes']:
            assert len({r['state'][field] for r in ape.values() if r['panel'] == panel}) == 1
    assert any(s['trace'] == 'AnvilTransactionTrace:18315' for s in states)
    cases = ethereum(ape, {'ethereum-sign-recover', 'chain-coincurve'})
    extra = ethereum(crypto, set())
    print('# Merged main score tables\n')
    print('Stock milliseconds are medians. Cells give median stock/runtime time and full paired range.')
    print('The score is 100 times the geometric mean of task medians. Pre means precompiled Epona.')
    for metric in ['first', 'warm', 'process', 'cpu']:
        table('Python ' + metric, data, GENERAL, MODES, metric)
    table('Ape process', ape, APE[:2], MODES[:3], 'process')
    table('Ape Python process CPU', ape, APE[:2], MODES[:3], 'cpu')
    table('Ethereum batches on 3.14', ape, cases, MODES[:3], 'wall')
    table('Ethereum batches on 3.12', crypto, extra, MODES[:2], 'wall')
    print('\n## Worker counters\n')
    print('Medians across five workers. RSS in MiB. Counts cover the whole worker.\n')
    print('| Task | Stock RSS | Epona RSS | CinderX RSS | PyPy RSS | T1 | T2 | T3 | CinderX compiled | Compile ms |')
    print('|---|' + '---:|' * 9)
    for task in GENERAL + APE:
        group = data if task in GENERAL else ape
        def sample(mode, *path):
            result = []
            for i in BLOCKS:
                value = group[task, mode, i]
                for key in path:
                    value = value[key]
                result.append(value)
            return median(result)
        rss = [f"{sample(m, 'rss')/1024:.1f}" if (task, m, 0) in group else '—' for m in MODES]
        hits = [sample('pre', 'stats', 'tier'+str(i), 'native_hits' if i == 3 else 'hits') for i in (1,2,3)]
        compiled = [sample('cinder', 'stats', k) for k in ('compiled', 'compile_ms')]
        print('|', ' | '.join(map(str, [task, *rss, *hits, *compiled])), '|')


if __name__ == '__main__':
    main()
