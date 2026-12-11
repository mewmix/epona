"""Bitwise read parity, exact text parity and arithmetic certificates."""

import json
import math
import random
import struct
import sys

from contracts import outcome, stock_checks
from lab import NUMERIC, experiment


def bits(value):
    return struct.pack('>d', value)


def decimal_inputs(floats, rng):
    lexemes = ['-0', '-0.0', '+1', ' 1.0 ', '1_0.2', '１２.０', 'nan(payload)',
               '1e10000', '-1e-10000', '.5', '1.', '.', '1.e+2', '1..0', '1\x00',
               '2.2250738585072012e-308', '2.2250738585072014e-308',
               '1.7976931348623157e308', '1.7976931348623159e308',
               '2.4703282292062327208828439643411068618252990130716238221279284e-324']
    lexemes += [repr(x) for x in floats if math.isfinite(x)]
    lexemes += [f'{rng.randint(-10**38, 10**38)}e{rng.randrange(-400, 400)}' for _ in range(4000)]
    return lexemes


def proof():
    scale = 1 << 52
    for k in range(1, 9):
        divisor = 10 ** k
        remainder = scale % divisor
        assert 0 < remainder and 10**8 * remainder < scale
    multiplier = 3435973837
    assert (2**32 - 1) * (10 * multiplier - (1 << 35)) < 1 << 35


def main():
    proof()
    rng = random.Random(445)
    floats = [struct.unpack('>d', rng.randbytes(8))[0] for _ in range(40000)]
    for exponent in range(-323, 309):
        x = float(f'1e{exponent}')
        floats.extend((x, -x, math.nextafter(x, math.inf), math.nextafter(x, 0)))
    floats.extend((0.0, -0.0, float('nan'), float('inf'), float('-inf')))
    ints = [-2**63, -2**63 - 1, 2**63 - 1, 2**63, 10**1000, 0]
    ints.extend(rng.randint(-2**63, 2**63 - 1) for _ in range(40000))
    for k in range(1, 20):
        ints.extend((10**k - 1, 10**k, 10**k + 1, 1 - 10**k, -10**k))
    values = floats + ints
    lexemes = decimal_inputs(floats, rng)
    expected_text = list(map(str, values))
    expected_parse = [outcome(lambda: bits(float(s))) for s in lexemes]
    expected_json = json.dumps(values)
    expected_read = repr(json.loads(expected_json))
    expected_contracts = stock_checks()
    for variant in NUMERIC:
        with experiment(variant) as probe:
            actual = list(map(probe.number_text, values))
            for index, (got, expected) in enumerate(zip(actual, expected_text)):
                assert got == expected, (variant, values[index], got, expected)
            for s, expected in zip(lexemes, expected_parse):
                got = outcome(lambda: bits(probe.number_parse(s)))
                assert got == expected, (variant, s, got, expected)
            assert json.dumps(values) == expected_json, variant
            assert repr(json.loads(expected_json)) == expected_read, variant
            assert stock_checks() == expected_contracts, variant
            previous = sys.get_int_max_str_digits()
            try:
                sys.set_int_max_str_digits(640)
                for value in (10**640, -10**640):
                    expect = outcome(lambda: str(value))
                    assert outcome(lambda: probe.number_text(value)) == expect
                    assert outcome(lambda: json.dumps(value)) == expect
            finally:
                sys.set_int_max_str_digits(previous)
    print(f'{len(values)} formats and {len(lexemes)} parses per variant; IFMA={probe.number_ifma()}')


if __name__ == '__main__':
    main()
