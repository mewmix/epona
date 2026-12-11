"""Measure guarded native representation preparation on the reference corpus."""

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

from epona.native_loader import core, hook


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repeats', type=int, default=7)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    rows = real_sets()

    def prepare(dense):
        result = hook._prepare_set_rows(rows, dense)
        assert result is not None
        return result

    tasks = {'python_int': lambda: python_ints(rows), 'native_ids': lambda: prepare(False),
             'native_dense': lambda: prepare(True)}
    sample_ms = measure(tasks, args.repeats)
    universe, count, words, offsets, dense_data = core._set_rows_layout(prepare(True))
    _, _, _, _, id_data = core._set_rows_layout(prepare(False))
    width = words * 8
    dense_masks = [int.from_bytes(dense_data[i * width:(i + 1) * width], sys.byteorder)
                   for i in range(count)]
    masks = python_ints(rows)
    pairs = list(itertools.combinations(range(count), 2))
    expected = [len(rows[a] & rows[b]) for a, b in pairs]
    assert [(masks[a] & masks[b]).bit_count() for a, b in pairs] == expected
    assert [(dense_masks[a] & dense_masks[b]).bit_count() for a, b in pairs] == expected
    report = dict(machine=platform.machine(), python=sys.version, workload='stdlib source',
                  rows=count, universe=universe, members=sum(map(len, rows)), dense_words=words,
                  pairs=len(pairs), parity=True,
                  payload_bytes={'original_set_tables': sum(map(sys.getsizeof, rows)),
                                 'native_ids': len(offsets) + len(id_data),
                                 'native_dense': len(offsets) + len(dense_data)},
                  median_ms={key: statistics.median(samples) for key, samples in sample_ms.items()},
                  samples_ms=sample_ms)
    rendered = json.dumps(report, indent=2) + '\n'
    if args.output:
        args.output.write_text(rendered)
    print(rendered, end='')


if __name__ == '__main__':
    main()
