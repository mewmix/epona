"""Differential and guard checks for the isolated native prepared-map build."""

import random

from epona import GUARD_FALLBACK, core
from prepared_dispatch import PreparedDispatch
from workloads import public_module


def fallback(fn, xs):
    return [fn((i, xs)) for i in range(len(list(xs)))]


def row(pair):
    i, values = pair
    total = 0.0
    for j, value in enumerate(values):
        total += value / (i + j + 1)
    return total


def failing_row(pair):
    index, values = pair
    total = 0.0
    for j, value in enumerate(values):
        total += value / (index + j + 1)
    return total / (index - 1)


def main():
    mod = public_module('spectral_norm')
    targets = (row, mod.part_A_times_u, mod.part_At_times_u)
    test = PreparedDispatch(fallback, targets, True)
    repeat = PreparedDispatch(fallback, targets, False)
    rng = random.Random(23)
    for fn in targets:
        for length in (1, 7, 130, 513):
            data = [rng.uniform(-1, 1) for _ in range(length)]
            expected = fallback(fn, data)
            assert test(fn, data) == repeat(fn, data) == expected
            data[0] *= 2
            assert test(fn, data) == fallback(fn, data)
        for data in ([], [1.0, 2, 3.0], [1, 2**110, 3], (1.5, 2.5), [1] * 130):
            assert test(fn, data) == fallback(fn, data)
    assert test.batches and repeat.batches
    assert test.unboxed == test.rows and repeat.unboxed > repeat.rows
    batches = test.batches
    plan = next(plan for (fn, _), plan in test.plans.items() if fn is row and plan is not None)
    assert core.vm_prepared_map(plan[2], [1.0] * 4097, True) is GUARD_FALLBACK
    failing = PreparedDispatch(fallback, (failing_row,), True)
    try:
        failing(failing_row, [1.0, 2.0])
    except ZeroDivisionError:
        assert failing.batches == 0 and next(iter(failing.plans.values())) is not None
    else:
        raise AssertionError('expected VM deopt and replay of division by zero')

    # The Python wrapper must see a changed dependency before using a plan.
    def changed(i, j):
        return float(i + j)

    mod.eval_A.__code__ = changed.__code__
    data = [1.0, 2.0, 3.0]
    assert test(mod.part_A_times_u, data) == fallback(mod.part_A_times_u, data)
    assert test.batches == batches
    try:
        core.vm_prepared_map(object(), data, True)
    except TypeError:
        pass
    else:
        raise AssertionError('accepted an invalid VM capsule')
    print('Prepared maps match CPython across lengths, mutations, fallback and dependency invalidation')


if __name__ == '__main__':
    main()
