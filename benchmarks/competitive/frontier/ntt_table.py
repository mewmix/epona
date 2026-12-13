"""Tabulate nanosecond samples from ntt_control.py on stdin."""
import json
from statistics import median
import sys

samples = list(map(json.loads, sys.stdin))
assert len(samples) == 40
print('# Exact convolution control\n')
print('Median milliseconds and median paired direct/NTT ratio over five inputs per length.\n')
print('| Length | C direct | C NTT | SymPy packed | SymPy NTT | Direct / NTT |')
print('|---:|---:|---:|---:|---:|---:|')
for n in sorted({r['n'] for r in samples}):
    block = [r for r in samples if r['n'] == n]
    assert sorted(r['block'] for r in block) == list(range(5))
    runs = [r['ns'] for r in block]
    times = [f'{median(t[key] for t in runs)/1e6:.4f}' if key in runs[0] else '—'
             for key in ['direct', 'ntt', 'packed', 'sympy_ntt']]
    ratio = median(t['direct']/t['ntt'] for t in runs)
    print('|', n, '|', ' | '.join(times), '|', f'{ratio:.2f}×', '|')
