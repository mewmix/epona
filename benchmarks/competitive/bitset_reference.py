#!/usr/bin/env python3
"""Compare exact intersection cardinality: sets, big ints, native dense/sparse.
Requires only Python and a C compiler (Apple clang on macOS). No Epona required.
"""
import argparse
import array
import ctypes as C
import io
import itertools
import json
import os
from pathlib import Path
import platform
import random
import statistics
import subprocess
import sys
import sysconfig
import tempfile
import timeit
import tokenize

SOURCE = r'''
#include <stdint.h>
#include <stddef.h>
#if defined(__aarch64__) || defined(__arm64__)
#include <arm_neon.h>
#define HAS_NEON 1
#else
#define HAS_NEON 0
#endif
int has_neon(void) { return HAS_NEON; }
void dense_scalar(const uint64_t *rows, size_t words, const uint32_t *pairs,
                  size_t n, uint32_t *out) {
    for (size_t p=0;p<n;p++) {
        const uint64_t *a=rows+(size_t)pairs[2*p]*words;
        const uint64_t *b=rows+(size_t)pairs[2*p+1]*words;
        uint32_t count=0;
        for(size_t i=0;i<words;i++) count+=__builtin_popcountll(a[i]&b[i]);
        out[p]=count;
    }
}
void dense_neon(const uint64_t *rows, size_t words, const uint32_t *pairs,
                size_t n, uint32_t *out) {
#if HAS_NEON
    for(size_t p=0;p<n;p++) {
        const uint64_t *a=rows+(size_t)pairs[2*p]*words;
        const uint64_t *b=rows+(size_t)pairs[2*p+1]*words;
        uint32x4_t sum=vdupq_n_u32(0);
        size_t i=0;
        for(;i+1<words;i+=2) {
            uint8x16_t x=vreinterpretq_u8_u64(vandq_u64(vld1q_u64(a+i),vld1q_u64(b+i)));
            sum=vpadalq_u16(sum,vpaddlq_u8(vcntq_u8(x)));
        }
        uint32_t count=vaddvq_u32(sum);
        for(;i<words;i++) count+=__builtin_popcountll(a[i]&b[i]);
        out[p]=count;
    }
#else
    dense_scalar(rows,words,pairs,n,out);
#endif
}
void sparse_merge(const uint32_t *data, const uint32_t *offsets,
                  const uint32_t *pairs, size_t n, uint32_t *out) {
    for(size_t p=0;p<n;p++) {
        uint32_t a=pairs[2*p], b=pairs[2*p+1];
        size_t i=offsets[a],j=offsets[b],ie=offsets[a+1],je=offsets[b+1];
        uint32_t count=0;
        while(i<ie && j<je) {
            uint32_t x=data[i], y=data[j];
            if(x==y){count++;i++;j++;}
            else if(x<y)i++;
            else j++;
        }
        out[p]=count;
    }
}
'''


def build(directory):
    src = Path(directory) / 'bitset.c'
    libpath = Path(directory) / ('bitset.dylib' if sys.platform == 'darwin' else 'bitset.so')
    src.write_text(SOURCE)
    cc = os.environ.get('CC', 'cc')
    version = subprocess.check_output([cc, '--version'], text=True).splitlines()[0]
    # Isolate the scalar-source control from compiler loop auto-vectorization.
    flags = ['-fno-vectorize', '-fno-slp-vectorize'] if 'clang' in version.lower() else ['-fno-tree-vectorize']
    subprocess.run([cc, '-O3', *flags, '-fPIC', '-dynamiclib' if sys.platform == 'darwin' else '-shared', str(src), '-o', str(libpath)], check=True)
    lib = C.CDLL(str(libpath))
    u32 = C.POINTER(C.c_uint32)
    for name in ('dense_scalar', 'dense_neon'):
        fn = getattr(lib, name)
        fn.argtypes = [C.POINTER(C.c_uint64), C.c_size_t, u32, C.c_size_t, u32]
        fn.restype = None
    lib.sparse_merge.argtypes = [u32, u32, u32, C.c_size_t, u32]
    lib.sparse_merge.restype = None
    lib.has_neon.restype = C.c_int
    return lib, version


def real_sets():
    root = Path(sysconfig.get_path('stdlib'))
    paths = sorted(root.glob('*.py'), key=lambda p: (-p.stat().st_size, p.name))[:128]
    return [frozenset(t.string for t in tokenize.tokenize(io.BytesIO(p.read_bytes()).readline)
                      if t.type == tokenize.NAME) for p in paths]


def ptr(buf, kind):
    return (kind * len(buf)).from_buffer(buf)


def probe(name, sets, lib, repeats, rng, universe=None):
    # Use the same mapping and universe for every converted representation.
    def mapping():
        keys = sorted(set().union(*sets)) if universe is None else range(universe)
        return {key: i for i, key in enumerate(keys)}

    width = len(mapping())
    words = (width + 127) // 128 * 2
    stride = words * 8
    pairs = list(itertools.combinations(range(len(sets)), 2))
    pair_buf = array.array('I', itertools.chain.from_iterable(pairs))
    pair_ptr = ptr(pair_buf, C.c_uint32)
    out = (C.c_uint32 * len(pairs))()

    def prepare_ints():
        ids = mapping()
        masks = []
        for row in sets:
            buf = bytearray((width + 7) // 8)
            for x in row:
                bit = ids[x]
                buf[bit >> 3] |= 1 << (bit & 7)
            masks.append(int.from_bytes(buf, 'little'))
        return masks

    def prepare_dense():
        ids = mapping()
        buf = bytearray(stride * len(sets))
        for i, row in enumerate(sets):
            base = i * stride
            for x in row:
                bit = ids[x]
                buf[base + (bit >> 3)] |= 1 << (bit & 7)
        data = array.array('Q')
        data.frombytes(buf)
        if sys.byteorder != 'little':
            data.byteswap()
        return ptr(data, C.c_uint64)

    def prepare_sparse():
        ids = mapping()
        data = array.array('I')
        offsets = array.array('I', [0])
        for row in sets:
            data.extend(sorted(ids[x] for x in row))
            offsets.append(len(data))
        return ptr(data, C.c_uint32), ptr(offsets, C.c_uint32)

    masks = prepare_ints()
    dense = prepare_dense()
    sparse, offsets = prepare_sparse()

    def hashes():
        return tuple(len(sets[i] & sets[j]) for i, j in pairs)

    def integers():
        return tuple((masks[i] & masks[j]).bit_count() for i, j in pairs)

    def native_dense(fn):
        fn(dense, words, pair_ptr, len(pairs), out)
        return tuple(out)

    def native_sparse():
        lib.sparse_merge(sparse, offsets, pair_ptr, len(pairs), out)
        return tuple(out)

    cases = {'sets': (hashes, None), 'int_bitset': (integers, prepare_ints),
             'dense_scalar': (lambda: native_dense(lib.dense_scalar), prepare_dense),
             'sparse_merge': (native_sparse, prepare_sparse)}
    if lib.has_neon():
        cases['dense_neon'] = (lambda: native_dense(lib.dense_neon), prepare_dense)
    expected = hashes()
    for label, (fn, _) in cases.items():
        assert fn() == expected, (name, label, 'parity failure')

    # Randomly interleave all cases and preparation measurements. Adaptive
    # repetitions aim for roughly 30 ms per sample, not per individual call.
    tasks = {label: fn for label, (fn, _) in cases.items()}
    tasks.update({'prep_int': prepare_ints, 'prep_dense': prepare_dense, 'prep_sparse': prepare_sparse})
    counts = {k: max(1, min(100, int(.03 / max(timeit.timeit(fn, number=1), 1e-9)))) for k, fn in tasks.items()}
    samples = {k: [] for k in tasks}
    for _ in range(repeats):
        order = list(tasks)
        rng.shuffle(order)
        for k in order:
            samples[k].append(timeit.timeit(tasks[k], number=counts[k]) * 1000 / counts[k])
    med = {k: statistics.median(v) for k,v in samples.items()}
    preps = {'sets': 0, 'int_bitset': med['prep_int'], 'dense_scalar': med['prep_dense'],
             'dense_neon': med['prep_dense'], 'sparse_merge': med['prep_sparse']}
    sizes = {'sets': sum(map(sys.getsizeof,sets)), 'int_bitset': sum(map(sys.getsizeof,masks)),
             'dense_scalar': C.sizeof(dense), 'dense_neon': C.sizeof(dense),
             'sparse_merge': C.sizeof(sparse)+C.sizeof(offsets)}
    density = sum(map(len, sets)) / (len(sets)*width)
    print(f'\n{name}: {len(sets)} sets, universe={width}, density={density:.3%}, pairs={len(pairs)}')
    print(f'{"Method":15} {"Prep ms":>9} {"Warm ms":>9} {"Total ms":>10} {"Warm x":>8} {"Total x":>8} {"KiB":>9}')
    rows = {}
    for label in cases:
        prep, warm = preps[label], med[label]
        rows[label] = dict(prep_ms=prep, warm_ms=warm, total_ms=prep+warm,
                           warm_speedup=med['sets']/warm, total_speedup=med['sets']/(prep+warm), bytes=sizes[label])
        print(f'{label:15} {prep:9.3f} {warm:9.3f} {prep+warm:10.3f} {med["sets"]/warm:8.2f} {med["sets"]/(prep+warm):8.2f} {sizes[label]/1024:9.1f}')
    print('Parity: PASS', flush=True)
    return dict(name=name, universe=width, density=density, pairs=len(pairs), results=rows,
                samples_ms=samples, parity=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--quick', action='store_true', help='fewer repeats and density cases')
    ap.add_argument('--output', default='bitset-frontier-results.json')
    args = ap.parse_args()
    assert array.array('I').itemsize == 4 and array.array('Q').itemsize == 8
    rng = random.Random(1729)
    repeats = 3 if args.quick else 7
    with tempfile.TemporaryDirectory() as tmp:
        lib, compiler = build(tmp)
        print(f'{platform.machine()} Python {platform.python_version()} | {compiler} | NEON={bool(lib.has_neon())}', flush=True)
        real = real_sets()
        results = [probe('stdlib source', real, lib, repeats, rng)]
        # Synthetic density sweep isolates density from vocabulary size and
        # holds the universe fixed, including unused identifiers.
        width = results[0]['universe']
        for density in ([.001,.01,.1] if args.quick else [.001,.005,.01,.02,.05,.1,.25,.5]):
            sets = [frozenset(rng.sample(range(width), max(1, round(width*density)))) for _ in range(64)]
            results.append(probe(f'density {density:.1%}', sets, lib, repeats, rng, width))
        report = dict(machine=platform.machine(), python=sys.version, compiler=compiler,
                      neon=bool(lib.has_neon()), repeats=repeats, workloads=results)
        Path(args.output).write_text(json.dumps(report, indent=2))
        print(f'\nSaved {args.output}')

if __name__ == '__main__':
    main()
