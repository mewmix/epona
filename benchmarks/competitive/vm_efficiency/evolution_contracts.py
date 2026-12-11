"""Targeted proof and differential qualification of the scalar-evolution pass."""

import random


def ascending(seed, stop, a, b):
    out = []
    for i in range(seed, stop, 3):
        out.append((i + a) ** 3 + i * i + a * b)
        out.append((i + a) ** 3 + i * i + a * b + 7)
    return out


def descending(seed, stop, a):
    out = []
    for i in range(seed, stop, -5):
        out.append((i + a) * (i + a + 1) // 2)
    return out


def affine(n, x, a, b):
    for _ in range(n):
        x = a * x + b
    return x


def affine_descending(start, stop, x, a):
    for _ in range(start, stop, -4):
        x = a * x - 3
    return x


def geometric(n, x, ratio, bias):
    total = 0
    for _ in range(n):
        total += x
        x = ratio * x + bias
    return total


def invariant(n, a, b):
    out = []
    for _ in range(n):
        out.append(a * b + 3)
    return out


def proof():
    from z3 import Ints, is_true, simplify

    x, h, a, b, c, d, total = Ints('x h a b c d total')

    def p(t):
        return a * t**3 + b * t**2 + c * t + d

    delta = h * (3*a*x*x + 2*b*x + c) + h*h * (3*a*x + b) + a*h**3
    delta2 = 6*a*x*h*h + 6*a*h**3 + 2*b*h*h
    delta3 = 6*a*h**3
    identities = (
        p(x + h) - p(x) == delta,
        p(x + 2*h) - 2*p(x + h) + p(x) == delta2,
        p(x + 3*h) - 3*p(x + 2*h) + 3*p(x + h) - p(x) == delta3,
        p(x + 4*h) - 4*p(x + 3*h) + 6*p(x + 2*h) - 4*p(x + h) + p(x) == 0,
        a*(a*x + b) + b == (a*a)*x + (a*b + b),
        total + c*x + d + c*(a*x + b) + d == total + (c*a + c)*x + (c*b + 2*d),
    )
    assert all(is_true(simplify(eq, som=True)) for eq in identities)


def check():
    import epona
    from epona.tier3 import vm_compiler
    from epona.tier3.scalar_evolution import reduce_evolution

    rng = random.Random(2365)
    tests = {
        ascending: [(rng.randint(-40, 40), rng.randint(-40, 40), rng.randint(-20, 20), rng.randint(-20, 20))
                    for _ in range(180)] + [(2**63 - 7, 2**63 - 1, 7, 9)],
        descending: [(rng.randint(-50, 50), rng.randint(-50, 50), rng.randint(-20, 20))
                     for _ in range(180)] + [(-2**63 + 7, -2**63, -7)],
        affine: [(rng.randint(-3, 30), rng.randint(-30, 30), rng.randint(-6, 6), rng.randint(-30, 30))
                 for _ in range(180)] + [(100, 10, 100, -9)],
        affine_descending: [(rng.randint(-30, 30), rng.randint(-30, 30), rng.randint(-10, 10), rng.randint(-3, 3))
                            for _ in range(100)] + [(2**63 - 2, 2**63 - 19, 12, -1)],
        geometric: [(rng.randint(-3, 30), rng.randint(-30, 30), rng.randint(-6, 6), rng.randint(-30, 30))
                    for _ in range(180)] + [(100, 10, 100, -9)],
        invariant: [(6, x, -x) for x in range(-25, 26)],
    }
    warm = {ascending: (2, 23, 7, 9), descending: (25, 2, -3), affine: (7, 3, -2, 1),
            affine_descending: (12, -4, 9, -2),
            geometric: (7, 3, -2, 1), invariant: (7, 3, -2)}
    expected = {fn: [(args, fn(*args)) for args in cases] for fn, cases in tests.items()}
    compile_vm = vm_compiler.compile_ir_to_vm_capsule
    observed = {}
    slots_added = {}

    def compile_evolution(ir):
        prior_slots = len(ir.slots)
        if reduce_evolution(ir):
            observed[ir.name] = tuple(ir.optimizations_applied)
            slots_added[ir.name] = len(ir.slots) - prior_slots
        return compile_vm(ir)

    vm_compiler.compile_ir_to_vm_capsule = compile_evolution
    try:
        with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                           hot_threshold=4, loop_threshold=2):
            for fn, cases in expected.items():
                for _ in range(6):
                    fn(*warm[fn])
                stats = epona.hook.code_stats(fn.__code__)
                assert stats['hits'] > 0 and fn.__name__ in observed, (fn, stats, observed)
                for args, result in cases:
                    assert fn(*args) == result, (fn, args, result)
            # Two cubic values separated by a constant need two values and
            # their common first/second differences. The third is invariant.
            assert slots_added['ascending'] == 4
            seed = int('1234567890123456789')
            assert affine(0, seed, 2, 1) is seed
    finally:
        vm_compiler.compile_ir_to_vm_capsule = compile_vm
    print(f'{sum(map(len, tests.values()))} differential inputs across {observed}')


if __name__ == '__main__':
    proof()
    check()
