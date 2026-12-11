"""Differential tests for the pinned repeated-layout JSON scanner."""

import argparse
from contextlib import nullcontext
import gc
import json
from pathlib import Path
import random

from hypothesis import Phase, given, settings, strategies as st

from contracts import outcome, stock_checks
from lab import DECODERS, STRING_SCANS, experiment


def aliasing():
    # Escaped and literal spellings share a canonical name. Equal prefixes
    # and a changed order must still take the ordinary insertion path.
    text = ('[{"region-id":1,"region-id-long":2},'
            '{"region\\u002did":3,"region-id-long":4,"region-id":5},'
            '{"region-id-long":6,"region-id":7}]')
    text = text[:-1] + ',' + text[1:-1] + ' ' * 160 + ']'
    rows = json.loads(text)
    keys = [next(key for key in row if key == 'region-id') for row in rows]
    assert all(key is keys[0] for key in keys)
    separate = json.loads(text)
    assert next(iter(separate[0])) is not keys[0]
    rows[0]['region-id'] = 'changed'
    rows[0]['extra'] = None
    assert [row['region-id'] for row in rows] == ['changed', 5, 7, 1, 5, 7]
    return rows


def reentrant_constant():
    calls = []
    decoder = None

    def constant(lexeme):
        calls.append(lexeme)
        # Re-enter the same scanner, then touch the decoder memo exposed by
        # GC traversal. The original scan's key sharing ends at the clear.
        inner = decoder.decode('{"region-id":42}')
        memo, = [value for value in gc.get_referents(decoder.scan_once) if type(value) is dict]
        memo.clear()
        return inner

    decoder = json.JSONDecoder(parse_constant=constant)
    text = '[' + ','.join(['{"region-id":1}'] * 4 + ['NaN'] + ['{"region-id":2}'] * 4) + ' ' * 160 + ']'
    rows = decoder.decode(text)
    keys = [next(iter(row)) for row in rows]
    return rows, calls, [key is keys[0] for key in keys], [key is keys[-1] for key in keys]


def pairs_identity():
    text = ('[{"region-id":1,"region\\u002did":2,"region-id":3},'
            '{"region-id":4}]')[:-1] + ' ' * 256 + ']'
    rows = json.loads(text, object_pairs_hook=tuple)
    keys = [key for row in rows for key, value in row]
    return rows, [key is keys[0] for key in keys]


def prefix_collisions():
    rows = []
    for i in range(10):
        keys = ('shared-prefix-a', 'shared-prefix-b', 'shared-prefix-c')
        rotations = keys[i % 3:] + keys[:i % 3]
        rows.append({key: i * 10 + j for j, key in enumerate(rotations)})
    text = json.dumps(rows, ensure_ascii=False).replace('prefix-b', 'prefix-💫')
    out = json.loads(text)
    return [tuple(row.items()) for row in out]


def contract_cases():
    values = stock_checks()
    values.update(aliasing=outcome(aliasing), reentrant_constant=outcome(reentrant_constant),
                  pairs_identity=outcome(pairs_identity), prefix_collisions=outcome(prefix_collisions))
    assert all('value' in values[name] for name in (
        'aliasing', 'reentrant_constant', 'pairs_identity', 'prefix_collisions'))
    return values


def documents(seed, corrupt):
    rng = random.Random(seed)
    key_ranges = ('shared-prefix-a', 'shared-prefix-b', 'name', 'méta', '地域', '🚀', '\ud800',
                  '\x00', '"', '\\', '', 'long' * 40)
    keys = [rng.choice(key_ranges) + str(i) for i in range(rng.randrange(1, 41))]
    atoms = [True, False, None, 2 ** 100, -0.0, 5e-324, -1.23e97, [], {}, 'déjà', '\ud800']

    def row(order):
        members = []
        for i in order:
            key = json.dumps(keys[i], ensure_ascii=rng.choice((True, False)))
            atom = rng.choice(atoms)
            value = json.dumps(atom, ensure_ascii=rng.choice((True, False)))
            if rng.randrange(12) == 0:
                value = '[' * 12 + '{"nested-name":' + value + '}' + ']' * 12
            members.append(key + rng.choice((':', ' \t: \n')) + value)
        return '{' + ', '.join(members) + '}'

    common = list(range(len(keys)))
    rows = [row(common) for _ in range(rng.randrange(2, 8))]
    rng.shuffle(common)
    rows += [row(common), row(common + common[:3]), row(common[:3])]
    text = '[' + ','.join(rows) + ' ' * 256 + ']'
    if corrupt:
        cut = rng.randrange(len(text))
        text = text[:cut] if corrupt == 1 else text[:cut] + corrupt + text[cut + 1:]
    return text


def qualify(variants):
    observed = {variant: 0 for variant in variants}

    @settings(max_examples=600, deadline=None, database=None, derandomize=True,
              phases=(Phase.generate,))
    @given(st.integers(min_value=0, max_value=2 ** 32 - 1), st.sampled_from((None, 1, '!', '"', '\\')))
    def verify(seed, corrupt):
        text = documents(seed, corrupt)
        expected = outcome(lambda: json.loads(text))
        for variant in variants:
            with experiment(variant):
                actual = outcome(lambda: json.loads(text))
            assert actual == expected, (variant, text, expected, actual)
            observed[variant] += 1

    verify()
    return observed


def scan_boundaries():
    results = []
    for unit in ('a', 'é', '☢', 'Ŝ', '\U00010001', '🍉'):
        for length in (0, 7, 8, 15, 16, 17, 23, 24, 31, 32, 33, 47, 48, 49, 63, 64, 65, 129):
            for shift in (0, 1, 7, 15, 31):
                prefix = '[' + ' ' * shift + '"' + unit * length
                for suffix in ('"]', '\\n' + unit * 51 + '"]', '\\uD800"]', '\\q"]', '\x1f"]',
                               '\x00\\q"]', '\\q\x00"]', '', '\\'):
                    text = prefix + suffix
                    for strict in (True, False):
                        results.append(outcome(lambda: json.loads(text, strict=strict)))
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--string-scan', action='store_true')
    args = parser.parse_args()
    variants = ('decode_control', 'shape_raw', *STRING_SCANS) if args.string_scan else DECODERS
    boundaries = scan_boundaries() if args.string_scan else []
    for variant in ('stock', *variants):
        with nullcontext() if variant == 'stock' else experiment(variant):
            contracts = contract_cases()
            if args.string_scan and variant != 'stock':
                assert scan_boundaries() == boundaries, variant
        if variant == 'stock':
            expected = contracts
        else:
            assert contracts == expected, variant
    observed = qualify(variants)
    args.output.write_text(json.dumps(dict(generated=observed, targeted=expected,
                                           scan_boundaries=len(boundaries)), indent=2) + '\n')
    print(f'{len(expected)} targeted contracts, {len(boundaries)} scan boundaries, and {observed} generated comparisons passed')


if __name__ == '__main__':
    main()
