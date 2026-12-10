"""Offline proof of unsigned 32-bit reciprocal quotient and digit extraction."""

import json

from z3 import Ints, Or, SolverFor, unsat


def reciprocal(divisor):
    largest = 2 ** 32 - 1
    for shift in range(32, 64):
        scale = 1 << shift
        multiplier = (scale + divisor - 1) // divisor
        error = multiplier * divisor - scale
        # n * multiplier / scale = n / divisor + n * error / (divisor * scale).
        # The error is strictly less than 1 / divisor, less than the distance
        # from the largest possible remainder to the next integer.
        if largest * error < scale and largest * multiplier < 2 ** 64:
            return shift, multiplier
    raise ValueError(f'No single-word reciprocal for {divisor}')


def prove(divisor):
    shift, multiplier = reciprocal(divisor)
    scale = 1 << shift
    n, q, r = Ints('n q r')
    proof = SolverFor('QF_LIA')
    proof.add(n >= 0, n < 2 ** 32, n == divisor * q + r, r >= 0, r < divisor)
    proof.add(Or(n * multiplier < q * scale, n * multiplier >= (q + 1) * scale))
    result = proof.check()
    assert result == unsat, (divisor, result)
    return dict(divisor=divisor, shift=shift, multiplier=multiplier, counterexample=str(result))


if __name__ == '__main__':
    print(json.dumps([prove(d) for d in (10, 100, 10000)], indent=2))
