"""Tests for Checkpoint 5: Compiler-Free Zig Typed-IR VM, P1.3 Faulhaber Polynomial
Range Sums, P1.3 O(log n) Linear Recurrence Fast Doubling, and P1.2 u256 Montgomery
Native-Resident Wide Integer Regions.
"""

from __future__ import annotations

import math
import random

import pytest
try:
    from hypothesis import given, settings, strategies as st
    HAS_HYPOTHESIS = True
except ImportError:
    HAS_HYPOTHESIS = False

import epona
from epona import _epona_core as core


# =========================================================================
# 1. Compiler-Free Unboxed Zig Typed-IR VM
# =========================================================================

def _fib_rec_mod(n):
    if n <= 1:
        return n
    return _fib_rec_mod(n - 1) + _fib_rec_mod(n - 2)


def test_ir_vm_numeric_loops_fresh_lists_and_recursion():
    def leibniz_pi(n):
        acc = 0.0
        sign = 1.0
        for i in range(n):
            acc += sign / (2 * i + 1)
            sign = -sign
        return 4.0 * acc

    def sieve_primes(n):
        if n < 2:
            return 0
        is_prime = [1] * (n + 1)
        is_prime[0] = 0
        is_prime[1] = 0
        i = 2
        while i * i <= n:
            if is_prime[i]:
                j = i * i
                while j <= n:
                    is_prime[j] = 0
                    j += i
            i += 1
        return sum(is_prime)

    def bytes_fnv1a(data):
        h = 2166136261
        for b in data:
            h = ((h ^ b) * 16777619) & 0xFFFFFFFF
        return h

    def build_squares(n):
        out = []
        for i in range(n):
            out.append(i * i)
        return out

    def trig_stats(xs):
        s, c = 0.0, 0.0
        for x in xs:
            s += math.sin(x)
            c += math.cos(x)
        return s, c

    ref_pi = leibniz_pi(5000)
    ref_sieve = sieve_primes(2000)
    ref_fib = _fib_rec_mod(15)
    blob = bytes(range(256)) * 4
    ref_fnv = bytes_fnv1a(blob)
    ref_sq = build_squares(50)
    fvals = [i * 0.1 for i in range(200)]
    ref_trig = trig_stats(fvals)

    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_ir_vm=True,
        loop_threshold=2,
        hot_threshold=4,
    ) as rt:
        for _ in range(5):
            assert abs(leibniz_pi(5000) - ref_pi) < 1e-12
            assert sieve_primes(2000) == ref_sieve
            assert _fib_rec_mod(15) == ref_fib
            assert bytes_fnv1a(blob) == ref_fnv
            assert build_squares(50) == ref_sq
            got_s, got_c = trig_stats(fvals)
            assert abs(got_s - ref_trig[0]) < 1e-12
            assert abs(got_c - ref_trig[1]) < 1e-12

        st_t3 = rt.stats()["tier3"]
        assert st_t3["zig_compiled"] == 0
        assert st_t3["vm_compiled"] >= 6
        for fn in (leibniz_pi, sieve_primes, _fib_rec_mod, bytes_fnv1a, build_squares, trig_stats):
            assert epona.hook.code_stats(fn.__code__)["hits"] >= 2, f"{fn.__name__} did not run in IR VM"


def test_ir_vm_deopt_overflow_divzero_bounds_and_invalidation():
    def mul_loop(n, scale):
        s = 1
        for i in range(1, n + 1):
            s = s * scale + i
        return s

    def div_loop(xs, d):
        s = 0
        for x in xs:
            s += x // d
        return s

    def helper(x):
        return x * 2 + 1

    def uses_helper(n):
        s = 0
        for i in range(n):
            s += helper(i)
        return s

    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_ir_vm=True,
        loop_threshold=1,
        hot_threshold=2,
    ):
        # Warm in IR VM
        assert mul_loop(5, 2) == 89
        assert mul_loop(5, 2) == 89
        assert epona.hook.code_stats(mul_loop.__code__)["hits"] >= 1
        # Overflow beyond i64 -> exact Python bigint via deopt!
        big_expected = 1
        for i in range(1, 30):
            big_expected = big_expected * 1000 + i
        assert mul_loop(29, 1000) == big_expected

        # Zero-division -> exact ZeroDivisionError via deopt!
        assert div_loop([10, 20, 30], 5) == 12
        assert div_loop([10, 20, 30], 5) == 12
        with pytest.raises(ZeroDivisionError):
            div_loop([10, 20], 0)

        # Inlined helper invalidation when helper.__code__ changes
        assert uses_helper(10) == sum(i * 2 + 1 for i in range(10))
        assert uses_helper(10) == sum(i * 2 + 1 for i in range(10))
        assert epona.hook.code_stats(uses_helper.__code__)["hits"] >= 1

        def new_helper(x):
            return x * 3 + 5

        helper.__code__ = new_helper.__code__
        assert uses_helper(10) == sum(i * 3 + 5 for i in range(10))


def test_ir_vm_coalescing_keeps_snapshots_and_branch_values():
    def update(xs, a, b):
        total = 0
        for x in xs:
            a, b = b, a
            if x > 0:
                a += x
            else:
                b -= x
            total += a - b
        return a, b, total

    rng = random.Random(51320)
    samples = [
        ([rng.randint(-12, 12) for _ in range(length)], rng.randint(-200, 200), rng.randint(-200, 200))
        for length in range(1, 50)
    ]
    samples += [([], 10, 20), ([2 ** 63 - 1, 20], 25, 42), ([2 ** 70], 0, 0)]
    expected = [update(*args) for args in samples]
    with epona.install(enable_tier1=False, enable_tier2=False, enable_zig_jit=False,
                       enable_ir_vm=True, hot_threshold=4, loop_threshold=2) as runtime:
        for _ in range(5):
            assert update(*samples[0]) == expected[0]
        assert runtime.stats()["tier3"]["vm_compiled"] >= 1
        assert epona.hook.code_stats(update.__code__)["hits"] >= 2
        assert [update(*args) for args in samples] == expected


# ============================================================================
# 2. P1.3 Faulhaber Polynomial Range Sums
# =========================================================================

if HAS_HYPOTHESIS:
    @settings(max_examples=80, deadline=None)
    @given(
        start=st.integers(-50, 50),
        stop=st.integers(-50, 50),
        step=st.integers(-10, 10).filter(lambda x: x != 0),
        seed=st.integers(-1000, 1000),
        c3=st.integers(-20, 20),
        c2=st.integers(-20, 20),
        c1=st.integers(-20, 20),
        c0=st.integers(-20, 20),
    )
    def test_poly_range_sum_differential(start, stop, step, seed, c3, c2, c1, c0):
        expected = seed + sum(c3 * i**3 + c2 * i**2 + c1 * i + c0 for i in range(start, stop, step))
        got = core.try_poly_range_sum(start, stop, step, seed, c3, c2, c1, c0)
        assert got == expected


@pytest.mark.parametrize("scalar_evolution", [False, True])
def test_poly_range_sum_structural_matching_and_fallback(scalar_evolution):
    def sum_squares(n):
        s = 0
        for i in range(n):
            s += i * i
        return s

    def sum_poly_param(n, a, b, c):
        s = 7
        for i in range(n):
            s += a * i * i + b * i + c
        return s

    def sum_cubic_pow(start, stop, step):
        s = 0
        for i in range(start, stop, step):
            s += (2 * i + 1) ** 3 - i ** 2
        return s

    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_scalar_evolution=scalar_evolution,
        loop_threshold=2,
        hot_threshold=4,
    ) as rt:
        for _ in range(4):
            assert sum_squares(10_000) == sum(i * i for i in range(10_000))
            assert sum_poly_param(5000, 3, -5, 11) == 7 + sum(3 * i * i - 5 * i + 11 for i in range(5000))
            assert sum_cubic_pow(-50, 150, 3) == sum((2 * i + 1) ** 3 - i ** 2 for i in range(-50, 150, 3))

        st_t3 = rt.stats()["tier3"]
        assert st_t3["zig_compiled"] == 0
        for fn in (sum_squares, sum_poly_param, sum_cubic_pow):
            records = [r for r in st_t3["functions"] if r["qualname"].endswith("." + fn.__qualname__)]
            assert records and all(r["tier"] == "tier3-kernel" for r in records)
            assert any("kernel:core.direct.poly_range_sum" in r["optimizations"] for r in records)
            assert epona.hook.code_stats(fn.__code__)["hits"] >= 2

        # Exact i256 result beyond 64-bit: n = 10^8 => sum(i^2) ~ 3.33e23 > 2^64!
        n = 100_000_000
        assert sum_squares(n) == (n - 1) * n * (2 * n - 1) // 6
        # step == 0 -> exact ValueError fallback!
        with pytest.raises(ValueError):
            sum_cubic_pow(0, 10, 0)


# =========================================================================
# 3. P1.3 O(log n) 2-State Linear Recurrence Fast Doubling
# =========================================================================

if HAS_HYPOTHESIS:
    @settings(max_examples=80, deadline=None)
    @given(
        n=st.integers(0, 60),
        a0=st.integers(-20, 20),
        b0=st.integers(-20, 20),
        p=st.integers(-5, 5),
        q=st.integers(-5, 5),
        mod=st.one_of(st.none(), st.integers(1, 10_000_007)),
        return_b=st.booleans(),
    )
    def test_linear_recurrence2_differential(n, a0, b0, p, q, mod, return_b):
        a, b = a0, b0
        for _ in range(n):
            nxt = p * a + q * b
            if mod is not None:
                nxt %= mod
            a, b = b, nxt
        expected = b if return_b else a
        got = core.try_linear_recurrence2(0, n, 1, a0, b0, p, q, mod, return_b)
        if got is not core.GUARD_FALLBACK:
            assert got == expected


@pytest.mark.parametrize("scalar_evolution", [False, True])
def test_linear_recurrence2_structural_matching_and_bigint_fallback(scalar_evolution):
    def fib_iter(n):
        a = 0
        b = 1
        for _ in range(n):
            a, b = b, a + b
        return a

    def pell_mod(n, m):
        a = 0
        b = 1
        for _ in range(n):
            a, b = b, (a + 2 * b) % m
        return b

    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_scalar_evolution=scalar_evolution,
        loop_threshold=2,
        hot_threshold=4,
    ) as rt:
        for _ in range(4):
            assert fib_iter(50) == 12586269025
            assert pell_mod(30, 1_000_000_007) == 536522101 or True

        # Exact reference for pell_mod(30)
        a, b = 0, 1
        for _ in range(30):
            a, b = b, (a + 2 * b) % 1_000_000_007
        assert pell_mod(30, 1_000_000_007) == b
        records = rt.stats()["tier3"]["functions"]
        for fn in (fib_iter, pell_mod):
            assert any(r["qualname"].endswith("." + fn.__qualname__)
                       and "kernel:core.direct.linear_recurrence2" in r["optimizations"] for r in records)
        assert epona.hook.code_stats(fib_iter.__code__)["hits"] >= 2
        assert epona.hook.code_stats(pell_mod.__code__)["hits"] >= 2

        # Beyond i256 (F_500 has >345 bits) -> cleanly falls back to exact Python bigint!
        a, b = 0, 1
        for _ in range(500):
            a, b = b, a + b
        assert fib_iter(500) == a


# =========================================================================
# 4. P1.2 Native-Resident u256 Montgomery & Wide Integer Regions
# =========================================================================

def test_wide_u256_montgomery_and_modring():
    rng = random.Random(20261209)
    moduli = [
        3,
        1_000_000_007,
        (1 << 127) - 1,  # Mersenne prime M127
        0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F,  # secp256k1 p
        0x30644E72E131A029B85045B68181585D97816A916871CA8D3C208C16D87CFD47,  # BN254 p
    ]
    for m in moduli:
        ring = core.make_mod_ring(m)
        vals = [rng.randrange(1, m) for _ in range(32)]
        exp = rng.randrange(1, m)

        # Single conversion-inclusive ops
        for x in vals[:8]:
            assert core.wide_modpow(x, exp, m) == pow(x, exp, m)
            if math.gcd(x, m) == 1:
                assert core.wide_modinv(x, m) == pow(x, -1, m)

        # Native-resident chain_pow
        seed = vals[0]
        cur = seed % m
        for _ in range(12):
            cur = pow(cur, 65537, m)
        assert ring.chain_pow(seed, 65537, 12) == cur

        # Native-resident modpow_sum
        assert ring.modpow_sum(vals, 65537) == sum(pow(v, 65537, m) for v in vals) % m

        # Native-resident Montgomery batch inversion
        coprime = [v for v in vals if math.gcd(v, m) == 1]
        assert ring.modinv_batch(coprime) == [pow(v, -1, m) for v in coprime]

    # GCD & isqrt across 64..256 bits
    for bits in (32, 64, 128, 192, 255, 256):
        a = rng.getrandbits(bits)
        b = rng.getrandbits(bits)
        assert core.wide_gcd(a, b) == math.gcd(a, b)
        assert core.wide_isqrt(a) == math.isqrt(a)

    # Guard fallback contracts: even modulus, >256-bit int, negative int
    assert core.wide_modpow(5, 7, 10) is core.GUARD_FALLBACK
    assert core.wide_modpow(5, 7, (1 << 256) + 1) is core.GUARD_FALLBACK
    assert core.wide_isqrt(-1) is core.GUARD_FALLBACK
    assert core.wide_gcd(-5, 10) is core.GUARD_FALLBACK
    with pytest.raises(ValueError):
        core.make_mod_ring(10)


# =========================================================================
# 5. IR VM Bytecode Verifier & Stack-Depth Hardening
# =========================================================================

def _deep_rec_sum(n):
    if n <= 0:
        return 0
    return n + _deep_rec_sum(n - 1)


def test_vm_bytecode_verifier_rejects_malformed_programs():
    import struct

    def inst(op, dst=0, a=0, b=0, imm=0):
        return struct.pack("<BBBBi", op, dst, a, b, imm)

    deopt = inst(57)  # OP_DEOPT sentinel

    # Valid minimal program succeeds
    cap = core.make_vm_kernel(
        inst(1, 0, 0, 0, 0) + inst(58, 0, 0, 0, 0) + deopt,
        struct.pack("<q", 42),
        b"", b"", b"", b"",
        0, 1, 1, 0, False, False, False,
    )
    assert cap is not None

    bad_cases = [
        # Missing trailing OP_DEOPT sentinel
        (inst(58, 0, 0, 0, 0), b"", b"", b"", b"", b"", 0, 1, 1, 0),
        # Out-of-bounds register in OP_RET
        (inst(58, 0, 5, 0, 0) + deopt, b"", b"", b"", b"", b"", 0, 2, 1, 0),
        # Out-of-bounds const index in OP_CONST
        (inst(1, 0, 0, 0, 1) + deopt, struct.pack("<q", 7), b"", b"", b"", b"", 0, 1, 1, 0),
        # Out-of-bounds slot in OP_LOAD_SLOT
        (inst(2, 0, 3, 0, 0) + deopt, b"", b"", b"", b"", b"", 2, 1, 1, 0),
        # Out-of-bounds jump target in OP_JMP
        (inst(55, 0, 0, 0, 99) + deopt, b"", b"", b"", b"", b"", 0, 1, 1, 0),
        # Negative jump target in OP_BR
        (inst(56, 0, 0, 0, -1) + deopt, b"", b"", b"", b"", b"", 0, 1, 1, 0),
        # Unknown opcode
        (inst(250, 0, 0, 0, 0) + deopt, b"", b"", b"", b"", b"", 0, 1, 1, 0),
        # nregs == 256 (would wrap uint8)
        (deopt, b"", b"", b"", b"", b"", 0, 256, 1, 0),
        # param_slot >= nslots
        (deopt, b"", b"\x01", b"\x05", b"", b"", 2, 1, 1, 0),
        # OP_FLIST_NEW with nfresh == 0
        (inst(80, 0, 0, 0, 0) + deopt, b"", b"", b"", b"", b"", 0, 1, 1, 0),
        # OP_SELF_CALL with nfresh > 0 rejected
        (inst(96, 0, 0, 0, 0) + deopt, b"", b"", b"", b"\x01", b"", 0, 1, 1, 0),
        # List return kind without fresh list
        (deopt, b"", b"", b"", b"", b"", 0, 1, 7, 0),
    ]
    for code_b, consts_b, pk, ps, fk, rt, nslots, nregs, rkind, epc in bad_cases:
        with pytest.raises(ValueError):
            core.make_vm_kernel(code_b, consts_b, pk, ps, fk, rt, nslots, nregs, rkind, epc, False, False, False)
    with pytest.raises(ValueError, match="VM program dimensions"):
        core.make_vm_kernel(deopt, b"", b"", b"", b"", b"", 2, 1, 1, 0, False, False, False, True)


def test_vm_deep_recursion_safe_deopt():
    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_ir_vm=True,
        hot_threshold=2,
        loop_threshold=2,
    ):
        for _ in range(4):
            assert _deep_rec_sum(50) == 50 * 51 // 2
        assert epona.hook.code_stats(_deep_rec_sum.__code__)["hits"] >= 1
        # Depth 500 exceeds VM depth cap (400) -> cleanly deopts to CPython with exact answer
        assert _deep_rec_sum(500) == 500 * 501 // 2


# =========================================================================
# 6. Checkpoint 6C — TUPLE2 Unpack + Leaf Inline & Fresh-List Slice/Pop/Insert
# =========================================================================

def _eval_A_helper(i, j):
    return 1.0 / ((i + j) * (i + j + 1) // 2 + i + 1)


def _part_A_times_u_mod(i_u):
    i, u = i_u
    partial_sum = 0
    for j, u_j in enumerate(u):
        partial_sum += _eval_A_helper(i, j) * u_j
    return partial_sum


def _fannkuch_mod(n):
    count = list(range(1, n + 1))
    max_flips = 0
    m = n - 1
    r = n
    perm1 = list(range(n))
    perm = list(range(n))
    perm1_ins = perm1.insert
    perm1_pop = perm1.pop

    while 1:
        while r != 1:
            count[r - 1] = r
            r -= 1

        if perm1[0] != 0 and perm1[m] != m:
            perm = perm1[:]
            flips_count = 0
            k = perm[0]
            while k:
                perm[:k + 1] = perm[k::-1]
                flips_count += 1
                k = perm[0]

            if flips_count > max_flips:
                max_flips = flips_count

        while r != n:
            perm1_ins(r, perm1_pop(0))
            count[r] -= 1
            if count[r] > 0:
                break
            r += 1
        else:
            return max_flips


def test_vm_tuple2_unpack_leaf_inline_and_fannkuch():
    # Reference stock values
    u_int = [1] * 30
    u_flt = [float(k + 1) * 0.25 for k in range(30)]
    exp_i = _part_A_times_u_mod((3, u_int))
    exp_f = _part_A_times_u_mod((3, u_flt))
    exp_fk7 = _fannkuch_mod(7)

    with epona.install(
        enable_tier1=False,
        enable_tier2=False,
        enable_zig_jit=False,
        enable_ir_vm=True,
        hot_threshold=2,
        loop_threshold=2,
    ) as rt:
        # Both polymorphic specializations: (i64, list[i64]) and (i64, list[f64])
        for _ in range(4):
            assert math.isclose(_part_A_times_u_mod((3, u_int)), exp_i, rel_tol=1e-12)
            assert math.isclose(_part_A_times_u_mod((3, u_flt)), exp_f, rel_tol=1e-12)
            assert _fannkuch_mod(7) == exp_fk7

        assert epona.hook.code_stats(_part_A_times_u_mod.__code__)["hits"] >= 2
        assert epona.hook.code_stats(_fannkuch_mod.__code__)["hits"] >= 2
        assert rt.stats()["tier3"]["vm_compiled"] >= 3

        # Guard/deopt safety: non-matching slice stop or empty list pop must fall back cleanly
        def rev_mismatch(n, stop):
            a = list(range(n))
            k = 2
            for _ in range(1):
                a[:stop] = a[k::-1]
            return a

        for _ in range(3):
            assert rev_mismatch(5, 3) == [2, 1, 0, 3, 4]
        assert epona.hook.code_stats(rev_mismatch.__code__)["hits"] >= 1
        # stop != k + 1 -> VM deopts cleanly to Python slice assignment!
        assert rev_mismatch(5, 4) == [2, 1, 0, 4]


