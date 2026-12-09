"""Sample leaf native PCs while running the full codec API on one CPU."""

import argparse
from bisect import bisect_right
from collections import Counter
import ctypes
from functools import lru_cache
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time

from workloads import setup


@lru_cache(maxsize=None)
def symbols(path):
    header = subprocess.check_output(['readelf', '-Whl', path], text=True)
    executable = bool(re.search(r'Type:\s+EXEC', header))
    page = os.sysconf('SC_PAGE_SIZE')
    segments = {}
    for line in header.splitlines():
        fields = line.split()
        if fields and fields[0] == 'LOAD' and 'E' in ''.join(fields[6:-1]):
            segments[int(fields[1], 16) // page * page] = int(fields[2], 16) // page * page
    for flags in (['-an', '-S'], ['-Dn', '-S']):
        proc = subprocess.run(['nm', *flags, path], capture_output=True, text=True)
        records = []
        for line in proc.stdout.splitlines():
            m = re.match(r'([0-9a-f]+) ([0-9a-f]+) [tTwWiI] (.+)', line)
            if m:
                start, size, name = m.groups()
                records.append((int(start, 16), int(size, 16), name))
        if records:
            records.sort()
            return executable, segments, [r[0] for r in records], records
    return executable, segments, [], []


def code_ranges():
    for line in Path('/proc/self/maps').read_text().splitlines():
        address, perms, offset, *other = line.split(maxsplit=5)
        if 'x' not in perms or len(other) < 3 or not other[-1].startswith('/'):
            continue
        start, stop = (int(p, 16) for p in address.split('-'))
        yield start, stop, int(offset, 16), other[-1]


def resolve(pc, mappings):
    for start, stop, offset, path in mappings:
        if start <= pc < stop:
            executable, segments, starts, records = symbols(path)
            address = pc if executable else pc - start + segments.get(offset, offset)
            i = bisect_right(starts, address) - 1
            if i >= 0 and address < starts[i] + records[i][1]:
                return Path(path).name, records[i][2]
            return Path(path).name, '[unresolved]'
    return '[unmapped]', '[unresolved]'


def phase(symbol):
    # Leaf attribution is a lower bound for costs inlined into other symbols.
    symbol = symbol.split('.org.', 1)[0]
    for pattern, label in (
        (r'scanstring|ascii_escape|escape_unicode|encode_basestring|utf8|UTF8|UTF_8', 'string scanning, UTF-8 and escaping'),
        (r'dg_strtod|dtoa|MatchNumber|match_number|Long_From|Float_From|Long_Format|DoubleToString|double_to_string|long_to_decimal|^(multadd|pow5mult|mult|lshift)\b', 'number conversion'),
        (r'dealloc|Dealloc|[DI]ecRef|[Ff]ree\b', 'destruction and explicit decref'),
        (r'PyUnicode|unicode_|_PyBytes|bytes_new|PyBytes_From', 'string allocation, copying and hashing'),
        (r'PyDict|PyList|dict_|list_extend|insertdict|lookdict|dictresize', 'dictionary and list operations'),
        (r'PyObject_Malloc|PyMem_|malloc|calloc|realloc|new_arena', 'generic allocation'),
        (r'scan_once|parse_object|parse_array|encoder_listencode|encoder_encode', 'structural dispatch and inlined work'),
    ):
        if re.search(pattern, symbol):
            return label
    return 'other or unresolved'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case', action='append', required=True)
    parser.add_argument('--sampler', required=True)
    parser.add_argument('--engine', choices=('stock', 'orjson', 'msgspec', 'simdjson', 'yyjson'), default='stock')
    parser.add_argument('--duration', type=float, default=1.25)
    parser.add_argument('--cpu', type=int, default=min(os.sched_getaffinity(0)))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    os.sched_setaffinity(0, {args.cpu})
    sampler = ctypes.CDLL(args.sampler)
    sampler.sample_stop.argtypes = (ctypes.POINTER(ctypes.c_uint64), ctypes.c_int)
    output = (ctypes.c_uint64 * 65536)()
    results = {}
    for case in args.case:
        if args.engine == 'stock':
            fn, inputs, units, _ = setup(case)
        else:
            from bench import make_function

            fn, inputs, units, _ = make_function(case, args.engine, 'equivalent')
        fn(*inputs)
        start = time.process_time()
        if sampler.sample_start() != 0:
            raise RuntimeError('SIGPROF timer could not start')
        calls = 0
        try:
            while time.process_time() - start < args.duration:
                for _ in range(128 if case == 'load-api' else 8 if units < 100 else 1):
                    fn(*inputs)
                    calls += 1
        finally:
            count = sampler.sample_stop(output, len(output))
        if count <= 0 or count == len(output):
            raise RuntimeError(f'Invalid sample count for {case}: {count}')
        maps = tuple(code_ranges())
        pcs = Counter(output[:count])
        by_symbol, by_phase = Counter(), Counter()
        for pc, n in pcs.items():
            path, symbol = resolve(pc, maps)
            by_symbol[f'{path}:{symbol}'] += n
            by_phase[phase(symbol)] += n
        results[case] = {'samples': count, 'calls': calls, 'phases': dict(by_phase.most_common()),
                         'symbols': dict(by_symbol.most_common()), 'raw_pc_counts': dict(pcs)}
    args.output.write_text(json.dumps({'engine': args.engine, 'python': sys.version, 'cpu': args.cpu,
                                      'results': results}, indent=2) + '\n')


if __name__ == '__main__':
    main()
