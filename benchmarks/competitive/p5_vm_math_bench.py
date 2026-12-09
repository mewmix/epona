"""Checkpoint 5 Benchmark:
1. Compiler-Free Zig Typed-IR VM & P1.3 Mathematical Reductions (Faulhaber poly sums,
   O(log n) 2-state linear recurrence fast doubling).
2. P1.2 Native-Resident vs Conversion-Inclusive u256 Montgomery / Wide Integer Regions.
"""

from __future__ import annotations

import json
import math
import random
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "src"))

import epona
from epona import _epona_core as core


def fib_rec(n):
    if n <= 1:
        return n
    return fib_rec(n - 1) + fib_rec(n - 2)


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


def poly_cubic(n):
    s = 0
    for i in range(n):
        s += 2 * i * i * i - 3 * i * i + 5 * i + 7
    return s


def fib_iter_mod(n, m):
    a, b = 0, 1
    for _ in range(n):
        a, b = b, (a + b) % m
    return a


def _med_ms(fn, args, rounds=7):
    samples = []
    for _ in range(rounds):
        t0 = time.perf_counter()
        res = fn(*args)
        samples.append((time.perf_counter() - t0) * 1000.0)
    return statistics.median(samples), res, samples


def main() -> None:
    blob = bytes(range(256)) * 256
    workloads = [
        ("leibniz_pi(200k)", leibniz_pi, (200_000,), (200,)),
        ("sieve_primes(100k)", sieve_primes, (100_000,), (100,)),
        ("fib_rec(28)", fib_rec, (28,), (10,)),
        ("bytes_fnv1a(64KiB)", bytes_fnv1a, (blob,), (b"abc",)),
        ("poly_cubic(200k)", poly_cubic, (200_000,), (20,)),
        ("fib_iter_mod(200k)", fib_iter_mod, (200_000, 1_000_000_007), (20, 1_000_000_007)),
    ]

    stock = {}
    for name, fn, args, _ in workloads:
        ms, ref, samples = _med_ms(fn, args, rounds=7)
        stock[name] = (ms, ref, samples)

    cf_results = {}
    with epona.install(enable_zig_jit=False, enable_tier1=False, enable_tier2=False, loop_threshold=2, hot_threshold=4) as rt:
        # Warm 2 calls on tiny args
        for _, fn, _, wargs in workloads:
            fn(*wargs)
            fn(*wargs)
        for name, fn, args, _ in workloads:
            ms, got, samples = _med_ms(fn, args, rounds=7)
            s_ms, ref, s_samples = stock[name]
            if isinstance(ref, float):
                assert abs(got - ref) < 1e-12
            else:
                assert got == ref
            cs = epona.hook.code_stats(fn.__code__)
            cf_results[name] = {
                "stock_ms": round(s_ms, 4),
                "epona_cf_ms": round(ms, 4),
                "speedup": round(s_ms / ms, 2),
                "hits": cs["hits"],
                "stock_samples_ms": [round(x, 4) for x in s_samples],
                "epona_samples_ms": [round(x, 4) for x in samples],
            }
        st_cf = rt.stats()["tier3"]
        fn_meta = {f["qualname"].split(".")[-1]: f for f in st_cf["functions"]}

    print("=== Checkpoint 5: Compiler-Free IR VM & P1.3 Math Reductions (7 rounds) ===")
    for name, r in cf_results.items():
        short = name.split("(")[0]
        meta = fn_meta.get(short, {})
        print(
            f"  {name:22s} stock={r['stock_ms']:7.3f} ms  cf={r['epona_cf_ms']:7.3f} ms  "
            f"speedup={r['speedup']:9.2f}x  tier={meta.get('tier','?'):12s}  compile={meta.get('compile_ms',0):.2f} ms"
        )

    # P1.2 Native-Resident vs Conversion-Inclusive u256 Benchmark (secp256k1 prime)
    p = 0xFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFFEFFFFFC2F
    rng = random.Random(42)
    vals = [rng.randrange(1, p) for _ in range(256)]
    exp_full = rng.randrange(1 << 250, p)
    ring = core.make_mod_ring(p)

    def stock_chain():
        x = vals[0]
        for _ in range(200):
            x = pow(x, 65537, p)
        return x

    def stock_modpow_sum():
        return sum(pow(v, 65537, p) for v in vals) % p

    def stock_modinv_batch():
        return [pow(v, -1, p) for v in vals]

    def stock_single_modpow():
        acc = 0
        for v in vals[:32]:
            acc ^= pow(v, exp_full, p)
        return acc

    def zig_single_modpow():
        acc = 0
        for v in vals[:32]:
            acc ^= core.wide_modpow(v, exp_full, p)
        return acc

    def stock_single_modinv():
        acc = 0
        for v in vals[:64]:
            acc ^= pow(v, -1, p)
        return acc

    def zig_single_modinv():
        acc = 0
        for v in vals[:64]:
            acc ^= core.wide_modinv(v, p)
        return acc

    def stock_gcd():
        acc = 0
        for i in range(0, 256, 2):
            acc ^= math.gcd(vals[i], vals[i + 1])
        return acc

    def zig_gcd():
        acc = 0
        for i in range(0, 256, 2):
            acc ^= core.wide_gcd(vals[i], vals[i + 1])
        return acc

    def stock_isqrt():
        acc = 0
        for v in vals:
            acc ^= math.isqrt(v)
        return acc

    def zig_isqrt():
        acc = 0
        for v in vals:
            acc ^= core.wide_isqrt(v)
        return acc

    wide_cases = [
        ("resident_chain_pow(200x,e=65537)", stock_chain, lambda: ring.chain_pow(vals[0], 65537, 200)),
        ("resident_modpow_sum(256x,e=65537)", stock_modpow_sum, lambda: ring.modpow_sum(vals, 65537)),
        ("resident_modinv_batch(256x,mont)", stock_modinv_batch, lambda: ring.modinv_batch(vals)),
        ("conv_wide_modpow(32x,256b_exp)", stock_single_modpow, zig_single_modpow),
        ("conv_wide_modinv(64x,256b)", stock_single_modinv, zig_single_modinv),
        ("conv_wide_gcd(128x,256b)", stock_gcd, zig_gcd),
        ("conv_wide_isqrt(256x,256b)", stock_isqrt, zig_isqrt),
    ]

    wide_results = {}
    print("\n=== P1.2 Native-Resident vs Conversion-Inclusive u256 (secp256k1 prime, 7 rounds) ===")
    for name, sfn, zfn in wide_cases:
        s_ms, s_ref, _ = _med_ms(sfn, (), rounds=7)
        z_ms, z_got, _ = _med_ms(zfn, (), rounds=7)
        assert z_got == s_ref, f"mismatch on {name}"
        sp = s_ms / z_ms
        wide_results[name] = {"stock_ms": round(s_ms, 4), "zig_ms": round(z_ms, 4), "speedup": round(sp, 2)}
        print(f"  {name:35s} stock={s_ms:7.3f} ms  zig={z_ms:7.3f} ms  speedup={sp:6.2f}x")

    out_path = Path(__file__).resolve().parent / "results" / "p5-ir-vm-math-wide.json"
    out_path.write_text(
        json.dumps(
            {
                "python": sys.version,
                "compiler_free_workloads": cf_results,
                "wide_u256": wide_results,
                "tier3_summary": {k: v for k, v in st_cf.items() if k != "functions"},
            },
            indent=2,
        )
        + "\n"
    )
    print(f"\nSaved results to {out_path}")


if __name__ == "__main__":
    main()
