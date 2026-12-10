"""Check algebraic candidates offline and retain reasons to reject wider contracts."""

import json

from z3 import BitVec, Ints, Solver, is_true, simplify, unsat


def prove():
    seed, a, b, c, d, e, f = Ints('seed a b c d e f')
    # Affine maps x -> a*x+b compose by (a,b) o (c,d) = (a*c,a*d+b).
    sequential = a * (c * (e * seed + f) + d) + b
    composed = (a * c * e) * seed + (a * c * f + a * d + b)
    assert is_true(simplify(sequential == composed, som=True))
    left, right, prefix = Ints('left right prefix')
    earlier = prefix + left
    later = earlier + right
    assert is_true(simplify(later - earlier == right, som=True))

    # A signed arithmetic shift and a mask recover the unique Euclidean
    # quotient/remainder by 2**k. The product clears only low bits, so it
    # stays in the original signed range, and adding the remainder recovers x.
    x = BitVec('x', 64)
    for k in range(63):
        divisor = 1 << k
        remainder = x & (divisor - 1)
        proof = Solver()
        proof.add((x >> k) * divisor + remainder != x)
        assert proof.check() == unsat, k

    # These widenings do change an observable Python result.
    large = 1e16
    left_fold = (large + (-large)) + 1.0
    grouped = large + ((-large) + 1.0)
    assert left_fold == 1.0 and grouped == 0.0
    return {
        'affine_composition_identity': 'proved',
        'integer_prefix_quotient_identity': 'proved',
        'power_of_two_signed_quotient_and_remainder': '63 counterexample queries unsatisfiable',
        'floating_sum_reassociation_counterexample': [left_fold, grouped],
    }


if __name__ == '__main__':
    print(json.dumps(prove(), indent=2))
