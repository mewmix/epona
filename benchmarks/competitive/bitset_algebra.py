"""Measure guarded native set preparation and batched algebra on the reference corpus."""

import argparse
import itertools
import json
import platform
import random
import statistics
import sys
import timeit
from pathlib import Path

from bitset_reference import real_sets

def stdlib_inputs():
    rows = real_sets()
    return rows, list(itertools.combinations(range(len(rows)), 2))


def overlap(rows, pairs):
    return [len(rows[i] & rows[j]) for i, j in pairs]


def measure(tasks, repeats):
    rng = random.Random(1729)
    counts = {key: max(1, min(100, int(0.03 / max(timeit.timeit(fn, number=1), 1e-9))))
              for key, fn in tasks.items()}
    samples = {key: [] for key in tasks}
    for _ in range(repeats):
        order = list(tasks)
        rng.shuffle(order)
        for key in order:
            count = counts[key]
            samples[key].append(timeit.timeit(tasks[key], number=count) * 1000 / count)
    return samples


def python_ints(rows):
    # Reference conversion, including deterministic key assignment.
    ids = {key: i for i, key in enumerate(sorted(set().union(*rows)))}
    width = (len(ids) + 7) // 8
    masks = []
    for row in rows:
        buf = bytearray(width)
        for key in row:
            bit = ids[key]
            buf[bit >> 3] |= 1 << (bit & 7)
        masks.append(int.from_bytes(buf, 'little'))
    return masks


def sweep(repeats, source):
    from epona.native_loader import core, hook

    rng = random.Random(1729)
    cases = [('stdlib source', source),
             ('small', [set(rng.sample(range(512), 4)) for _ in range(48)]),
             ('dense', [set(rng.sample(range(512), 128)) for _ in range(48)]),
             ('large uneven', [set(rng.sample(range(262_144), 2400 if i < 8 else 25))
                               for i in range(48)]),
             ('large sparse', [set(rng.sample(range(262_144), 512)) for _ in range(48)]),
             ('wide sparse', [set(rng.sample(range(4_194_304), 64)) for _ in range(1024)]),
             ('skewed', [set(range(64)) | set(rng.sample(range(64, 65_536), 128))
                         for _ in range(96)])]
    report = []
    for name, rows in cases:
        count = len(rows)
        all_pairs = list(itertools.combinations(range(count), 2))
        for pair_count in (1, 64, min(8192, len(all_pairs))):
            pairs = rng.sample(all_pairs, pair_count)
            plan = core._set_pairs(pairs, count)
            snapshot = hook._prepare_set_rows(rows, False)
            assert snapshot is not None
            costs = hook._set_admission(rows, pairs, 0)
            choice = core._set_choice(snapshot, plan)

            def stock():
                return [len(rows[a] & rows[b]) for a, b in pairs]

            def native(mode):
                prepared = hook._prepare_set_rows(rows, False)
                return core._set_batch(prepared, core._set_pairs(pairs, count), 0, True, mode)

            tasks = {'stock': stock}
            expected = stock()
            for mode, label in enumerate(('auto', 'dense', 'sparse', 'mixed')):
                assert native(mode) == expected
                tasks[label] = lambda mode=mode: native(mode)
            samples = measure(tasks, repeats)
            report.append(dict(workload=name, rows=count, universe=core._set_rows_layout(snapshot)[0],
                               pairs=pair_count, parity=True, admission_ns=costs,
                               profitable=bool(costs and costs[0] < 0.65 * costs[1]), choice=choice,
                               median_ms={key: statistics.median(values) for key, values in samples.items()},
                               samples_ms=samples))
    return report


def gram_sweep(repeats, source):
    from epona.native_loader import core, hook

    try:
        import numpy as np
        import scipy
        from scipy.sparse import csr_matrix
    except ImportError:
        scipy = None
    rng = random.Random(989)
    workloads = [('stdlib source', source),
                 ('rare keys', [set(rng.sample(range(262_144), 96)) for _ in range(160)]),
                 ('skewed', [set(range(64)) | set(rng.sample(range(64, 262_144), 96)) for _ in range(160)])]
    report = []
    for name, rows in workloads:
        count = len(rows)
        pairs = list(itertools.combinations(range(count), 2))
        plan = core._set_pairs(pairs, count)
        snapshot = hook._prepare_set_rows(rows, False)
        assert snapshot is not None
        expected = overlap(rows, pairs)

        def complete(mode):
            return core._set_batch(hook._prepare_set_rows(rows, False), core._set_pairs(pairs, count), 0, True, mode)

        masks = python_ints(rows)
        tasks = {'stock': lambda: overlap(rows, pairs),
                 'warm_integer': lambda: [(masks[a] & masks[b]).bit_count() for a, b in pairs]}
        for mode, label in ((0, 'adaptive'), (1, 'dense'), (2, 'sparse'), (4, 'inverted'), (5, 'hybrid')):
            tasks['complete_' + label] = lambda mode=mode: complete(mode)
        if scipy:
            a, b = np.asarray(pairs).T

            def make_csr():
                prepared = hook._prepare_set_rows(rows, False)
                universe, _, _, offsets, ids = core._set_rows_layout(prepared)
                return csr_matrix((np.ones(len(ids) // 4, dtype=np.int64), np.frombuffer(ids, dtype=np.uint32),
                                   np.frombuffer(offsets, dtype=np.uint32)), shape=(count, universe))

            csr = make_csr()

            def scipy_gram(matrix):
                return np.asarray((matrix @ matrix.T)[a, b]).ravel().tolist()

            tasks['complete_scipy'] = lambda: scipy_gram(make_csr())
            tasks['warm_scipy'] = lambda: scipy_gram(csr)
        for key, fn in tasks.items():
            assert fn() == expected, key
        samples = measure(tasks, repeats)
        report.append(dict(workload=name, rows=count, pairs=len(pairs), parity=True,
                           scipy=scipy.__version__ if scipy else None, choice=core._set_choice(snapshot, plan),
                           median_ms={key: statistics.median(values) for key, values in samples.items()},
                           samples_ms=samples))
    return report


def main():
    from epona.native_loader import core, hook

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=7)
    parser.add_argument('--output', type=Path)
    parser.add_argument('--sweep', action='store_true')
    parser.add_argument('--gram', action='store_true')
    args = parser.parse_args()
    rows = real_sets()

    def prepare(dense):
        result = hook._prepare_set_rows(rows, dense)
        assert result is not None
        return result

    snapshot = prepare(True)
    universe, count, words, offsets, dense_data = core._set_rows_layout(snapshot)
    _, _, _, _, id_data = core._set_rows_layout(prepare(False))
    width = words * 8
    dense_masks = [int.from_bytes(dense_data[i * width:(i + 1) * width], sys.byteorder)
                   for i in range(count)]
    masks = python_ints(rows)
    pairs = list(itertools.combinations(range(count), 2))
    plan = core._set_pairs(pairs, count)

    def stock():
        return [len(rows[a] & rows[b]) for a, b in pairs]

    def integers(prepared):
        return [(prepared[a] & prepared[b]).bit_count() for a, b in pairs]

    def native_complete():
        return core._set_batch(prepare(True), core._set_pairs(pairs, count))

    expected = stock()
    assert integers(masks) == expected
    assert [(dense_masks[a] & dense_masks[b]).bit_count() for a, b in pairs] == expected
    assert core._set_batch(snapshot, plan, 0, False) == expected
    assert core._set_batch(snapshot, plan) == expected
    assert native_complete() == expected
    tasks = {'prep_python_int': lambda: python_ints(rows), 'prep_native_ids': lambda: prepare(False),
             'prep_native_dense': lambda: prepare(True), 'prep_pair_plan': lambda: core._set_pairs(pairs, count),
             'stock_sets': stock, 'warm_python_int': lambda: integers(masks),
             'warm_native_scalar_source': lambda: core._set_batch(snapshot, plan, 0, False),
             'warm_native_vector': lambda: core._set_batch(snapshot, plan),
             'complete_python_int': lambda: integers(python_ints(rows)), 'complete_native_vector': native_complete}
    sample_ms = measure(tasks, args.repeats)
    report = dict(machine=platform.machine(), python=sys.version, workload='stdlib source',
                  rows=count, universe=universe, members=sum(map(len, rows)), dense_words=words,
                  pairs=len(pairs), parity=True,
                  payload_bytes={'original_set_tables': sum(map(sys.getsizeof, rows)),
                                 'native_ids': len(offsets) + len(id_data),
                                 'native_dense': len(offsets) + len(dense_data)},
                  median_ms={key: statistics.median(samples) for key, samples in sample_ms.items()},
                  samples_ms=sample_ms)
    if args.sweep:
        report['sweep'] = sweep(args.repeats, rows)
    if args.gram:
        report['gram'] = gram_sweep(args.repeats, rows)
    rendered = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered, end='')


if __name__ == '__main__':
    main()
