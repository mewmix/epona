"""Offline algebra proof and differential tests on the unchanged spectral norm functions."""

from hypothesis import Phase, given, settings, strategies as st
from z3 import Int, is_true, simplify

import epona
from epona.tier3 import vm_compiler

from strength_reduction import reduce_triangular
from workloads import public_module


def prove():
    k = Int('k')
    even, odd = 2 * k, 2 * k + 1
    for x, half_factor, other_factor in ((even, k, even + 1), (odd, k + 1, odd)):
        assert is_true(simplify(x * (x + 1) == 2 * half_factor * other_factor, som=True))
    x = Int('x')
    assert is_true(simplify((x + 1) * (x + 2) == x * (x + 1) + 2 * (x + 1), som=True))
    assert is_true(simplify((x + 2) - (x + 1) == 1, som=True))


def outcome(fn, args):
    try:
        value = fn(args)
        return type(value), repr(value)
    except (ArithmeticError, ValueError) as exc:
        return type(exc), exc.args


def check():
    orig, candidate = public_module('spectral_norm'), public_module('spectral_norm')
    compile_vm = vm_compiler.compile_ir_to_vm_capsule
    matched = set()

    def transform(ir):
        if reduce_triangular(ir):
            matched.add(ir.name)
        return compile_vm(ir)

    integers = st.integers(-100, 100)
    floats = st.floats(allow_nan=False, allow_infinity=False)
    names = ('part_A_times_u', 'part_At_times_u')
    cases = []

    @settings(max_examples=300, deadline=None, derandomize=True, database=None, phases=(Phase.generate,))
    @given(st.one_of(st.integers(-1000, 1000), st.sampled_from((-2 ** 63, 2 ** 63 - 1, 2 ** 64))),
           st.one_of(*(st.lists(elements, max_size=64) for elements in (integers, floats, integers | floats))))
    def collect(index, data):
        args = index, data
        cases.append((args, [outcome(getattr(orig, name), args) for name in names]))

    collect()

    vm_compiler.compile_ir_to_vm_capsule = transform
    try:
        with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                           hot_threshold=4, loop_threshold=2):
            for name in names:
                fn = getattr(candidate, name)
                for _ in range(5):
                    fn((4, [1.0, 2.0, 3.0, 4.0]))
                assert epona.hook.code_stats(fn.__code__)['hits'] > 0
            for args, expected in cases:
                assert [outcome(getattr(candidate, name), args) for name in names] == expected, args
    finally:
        vm_compiler.compile_ir_to_vm_capsule = compile_vm
    assert matched == {'part_A_times_u', 'part_At_times_u'}, matched


if __name__ == '__main__':
    prove()
    check()
    print('Exact finite-difference identities and 300 differential inputs passed for each spectral norm function')
