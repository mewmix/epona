"""Comprehensive empirical benchmark for Campaign A: Exact Convolution & NTT Frontier.

Measures:
  1. NTT variant ablation: C ntt_control.c vs Zig scalar_mod, barrett_r2, montgomery_r2,
     shoup_r2, shoup_r4, shoup_r4_simd (both -mcpu=baseline and -mcpu=native).
  2. Algorithm comparison: Direct, Karatsuba, Zig Kronecker, Multi-prime NTT,
     Overlap-Add NTT, Adaptive Auto, FLINT (fmpz_poly), GMP (gmpy2 Kronecker),
     SymPy (convolution_int, convolution_ntt, dup_mul).
  3. Regimes: length sweep (64..32768), coefficient bit-width (7b, 16b, 32b, 60b signed),
     density (100%, 10%, 1%), unequal lengths (skewed), cross-correlation, and
     conversion-cost breakdown (native-only vs Python list-to-list).

Outputs structured JSON lines for reproducible ledger and table generation.
"""

from __future__ import annotations

import argparse
import ctypes as ct
import json
import os
import random
import statistics
import sys
import time
from pathlib import Path

import flint
import gmpy2
from sympy.discrete.convolutions import convolution_int, convolution_ntt
from sympy.polys.densearith import dup_mul
from sympy.polys.domains import ZZ


VARIANTS = {
    "scalar_mod": 0,
    "barrett_r2": 1,
    "montgomery_r2": 2,
    "shoup_r2": 3,
    "shoup_r4": 4,
    "shoup_r4_simd": 5,
}

ALGOS = {
    "auto": 0,
    "direct": 1,
    "karatsuba": 2,
    "kronecker": 3,
    "ntt": 4,
    "ntt_overlap_add": 5,
}


def load_zig_lib(path: str):
    lib = ct.CDLL(path)
    lib.za_convolve_i64_fast.argtypes = [
        ct.POINTER(ct.c_int64),
        ct.c_size_t,
        ct.POINTER(ct.c_int64),
        ct.c_size_t,
        ct.POINTER(ct.c_int64),
        ct.c_size_t,
        ct.c_uint8,
        ct.c_uint8,
        ct.c_uint8,
        ct.POINTER(ct.c_uint8),
    ]
    lib.za_convolve_i64_fast.restype = ct.c_int

    lib.za_convolve_i64_to_i256_limbs.argtypes = [
        ct.POINTER(ct.c_int64),
        ct.c_size_t,
        ct.POINTER(ct.c_int64),
        ct.c_size_t,
        ct.POINTER(ct.c_uint64),
        ct.c_size_t,
        ct.c_uint8,
        ct.c_uint8,
        ct.c_uint8,
        ct.POINTER(ct.c_uint8),
    ]
    lib.za_convolve_i64_to_i256_limbs.restype = ct.c_int
    return lib


def zig_convolve_native_i64(lib, ca, na, cb, nb, out_buf, out_len, mode=0, algo=0, variant=5):
    nprimes = ct.c_uint8(0)
    rc = lib.za_convolve_i64_fast(ca, na, cb, nb, out_buf, out_len, mode, algo, variant, ct.byref(nprimes))
    if rc <= 0:
        raise RuntimeError(f"za_convolve_i64_fast failed: rc={rc}")
    return rc, nprimes.value


def zig_convolve_native_i256(lib, ca, na, cb, nb, out_limbs, out_len, mode=0, algo=0, variant=5):
    nprimes = ct.c_uint8(0)
    rc = lib.za_convolve_i64_to_i256_limbs(
        ca, na, cb, nb, out_limbs, out_len, mode, algo, variant, ct.byref(nprimes)
    )
    if rc <= 0:
        raise RuntimeError(f"za_convolve_i64_to_i256_limbs failed: rc={rc}")
    return rc, nprimes.value


def limbs_to_py_ints(limbs, out_len):
    res = [0] * out_len
    for i in range(out_len):
        base = i * 4
        v = limbs[base] | (limbs[base + 1] << 64) | (limbs[base + 2] << 128) | (limbs[base + 3] << 192)
        if limbs[base + 3] >= (1 << 63):
            v -= 1 << 256
        res[i] = v
    return res


def gmpy2_kronecker(a: list[int], b: list[int]) -> list[int]:
    """Exact signed Kronecker substitution using gmpy2.mpz (GMP backend)."""
    if not a or not b:
        return []
    max_a = max(abs(x) for x in a)
    max_b = max(abs(x) for x in b)
    if max_a == 0 or max_b == 0:
        return [0] * (len(a) + len(b) - 1)
    bound = min(len(a), len(b)) * max_a * max_b
    has_neg = any(x < 0 for x in a) or any(x < 0 for x in b)
    bits = (2 * bound + 1).bit_length() if has_neg else (bound + 1).bit_length()
    # Use byte-aligned packing for fast mpz.from_bytes / to_bytes? Compare against shift-add.
    # Byte-aligned width W_bytes makes packing/unpacking O(n) via Python bytes -> GMP!
    w_bytes = (bits + 7) // 8
    w_bits = w_bytes * 8
    base = 1 << w_bits
    half = 1 << (w_bits - 1)

    def pack(poly):
        lead = 0
        for c in reversed(poly):
            if c:
                lead = -1 if c < 0 else 1
                break
        if lead == 0:
            return 0, gmpy2.mpz(0)
        buf = bytearray(len(poly) * w_bytes)
        borrow = 0
        for idx, c in enumerate(poly):
            val = c * lead - borrow
            if val < 0:
                val += base
                borrow = 1
            else:
                borrow = 0
            off = idx * w_bytes
            buf[off : off + w_bytes] = val.to_bytes(w_bytes, "little")
        return lead, gmpy2.mpz(int.from_bytes(buf, "little"))

    sa, pa = pack(a)
    sb, pb = pack(b)
    if sa == 0 or sb == 0:
        return [0] * (len(a) + len(b) - 1)
    prod = pa * pb
    out_len = len(a) + len(b) - 1
    raw = int(prod).to_bytes(out_len * w_bytes + w_bytes, "little")
    mul = sa * sb
    res = [0] * out_len
    borrow = 0
    for idx in range(out_len):
        off = idx * w_bytes
        coeff = int.from_bytes(raw[off : off + w_bytes], "little") + borrow
        if has_neg and coeff >= half:
            borrow = 1
            val = coeff - base
        elif coeff >= base:
            borrow = 1
            val = coeff - base
        else:
            borrow = 0
            val = coeff
        res[idx] = val * mul
    return res


def flint_convolve_e2e(a: list[int], b: list[int]) -> list[int]:
    p = flint.fmpz_poly(a) * flint.fmpz_poly(b)
    out = [int(c) for c in p.coeffs()]
    target = len(a) + len(b) - 1
    if len(out) < target:
        out.extend([0] * (target - len(out)))
    return out


def run_variant_ablation(zig_base, zig_native, c_ctrl_path, blocks=5):
    c_lib = ct.CDLL(c_ctrl_path)
    c_lib.product.argtypes = [ct.c_char_p, ct.c_char_p, ct.c_uint, ct.POINTER(ct.c_uint32), ct.c_int]
    c_lib.product.restype = ct.c_int

    rng = random.Random(2887)
    rows = []
    # Warm up twiddle caches outside timing for steady-state variant comparison
    for n in (64, 256, 1024, 2048, 4096, 8192, 16384, 32768):
        out_len = 2 * n - 1
        a_list = [rng.randrange(128) for _ in range(n)]
        b_list = [rng.randrange(128) for _ in range(n)]
        ca = (ct.c_int64 * n)(*a_list)
        cb = (ct.c_int64 * n)(*b_list)
        cout = (ct.c_int64 * out_len)()
        for lib in (zig_base, zig_native):
            zig_convolve_native_i64(lib, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["shoup_r4_simd"])

    for n in (64, 256, 1024, 2048, 4096, 8192, 16384, 32768):
        out_len = 2 * n - 1
        for block in range(blocks):
            a_list = [rng.randrange(128) for _ in range(n)]
            b_list = [rng.randrange(128) for _ in range(n)]
            ab = bytes(a_list)
            bb = bytes(b_list)
            c_out = (ct.c_uint32 * (2 * n))()
            ca = (ct.c_int64 * n)(*a_list)
            cb = (ct.c_int64 * n)(*b_list)
            cout = (ct.c_int64 * out_len)()

            # Reference via FLINT
            ref = flint_convolve_e2e(a_list, b_list)

            cases = {
                "c_direct": lambda: (ct.memset(c_out, 0, ct.sizeof(c_out)), c_lib.product(ab, bb, n, c_out, 0)),
                "c_ntt": lambda: (ct.memset(c_out, 0, ct.sizeof(c_out)), c_lib.product(ab, bb, n, c_out, 1)),
                "zig_direct": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["direct"], 5),
                "zig_scalar_mod": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["scalar_mod"]),
                "zig_barrett_r2": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["barrett_r2"]),
                "zig_mont_r2": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["montgomery_r2"]),
                "zig_shoup_r2": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["shoup_r2"]),
                "zig_shoup_r4": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["shoup_r4"]),
                "zig_shoup_r4_simd_base": lambda: zig_convolve_native_i64(zig_base, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["shoup_r4_simd"]),
                "zig_shoup_r4_simd_avx2": lambda: zig_convolve_native_i64(zig_native, ca, n, cb, n, cout, out_len, 0, ALGOS["ntt"], VARIANTS["shoup_r4_simd"]),
            }
            names = list(cases)
            rng.shuffle(names)
            timings = {}
            for name in names:
                reps = 20 if n <= 256 else 5 if n <= 2048 else 1
                t0 = time.perf_counter_ns()
                for _ in range(reps):
                    cases[name]()
                dt = (time.perf_counter_ns() - t0) / reps
                timings[name] = dt
                # Verify exactness on block 0
                if block == 0:
                    if name.startswith("c_"):
                        assert list(c_out[:out_len]) == ref, f"mismatch {name} n={n}"
                    else:
                        assert list(cout[:out_len]) == ref, f"mismatch {name} n={n}"
            row = {"section": "variant_ablation", "n": n, "block": block, "ns": timings}
            rows.append(row)
            print(json.dumps(row), flush=True)
    return rows


def run_algorithm_matrix(zig_base, blocks=5):
    rng = random.Random(314159)
    rows = []

    scenarios = [
        # (name, na, nb, lo, hi, density, mode)
        ("dense_u7_64", 64, 64, 0, 127, 1.0, 0),
        ("dense_u7_256", 256, 256, 0, 127, 1.0, 0),
        ("dense_u7_1024", 1024, 1024, 0, 127, 1.0, 0),
        ("dense_u7_4096", 4096, 4096, 0, 127, 1.0, 0),
        ("dense_u7_16384", 16384, 16384, 0, 127, 1.0, 0),
        ("dense_u7_32768", 32768, 32768, 0, 127, 1.0, 0),
        ("signed_i16_1024", 1024, 1024, -32768, 32767, 1.0, 0),
        ("signed_i16_4096", 4096, 4096, -32768, 32767, 1.0, 0),
        ("signed_i16_16384", 16384, 16384, -32768, 32767, 1.0, 0),
        ("signed_i32_1024", 1024, 1024, -(1 << 30), (1 << 30) - 1, 1.0, 0),
        ("signed_i32_4096", 4096, 4096, -(1 << 30), (1 << 30) - 1, 1.0, 0),
        ("signed_i32_16384", 16384, 16384, -(1 << 30), (1 << 30) - 1, 1.0, 0),
        ("signed_i60_1024", 1024, 1024, -(1 << 59), (1 << 59) - 1, 1.0, 0),
        ("signed_i60_4096", 4096, 4096, -(1 << 59), (1 << 59) - 1, 1.0, 0),
        ("sparse_1pct_4096", 4096, 4096, -1000, 1000, 0.01, 0),
        ("sparse_5pct_4096", 4096, 4096, -1000, 1000, 0.05, 0),
        ("sparse_1pct_16384", 16384, 16384, -1000, 1000, 0.01, 0),
        ("skewed_64x16384", 64, 16384, -1000, 1000, 1.0, 0),
        ("skewed_256x32768", 256, 32768, -1000, 1000, 1.0, 0),
        ("skewed_512x32768", 512, 32768, -1000, 1000, 1.0, 0),
        ("correlate_4096", 4096, 4096, -1000, 1000, 1.0, 1),
    ]

    for sc_name, na, nb, lo, hi, density, mode in scenarios:
        out_len = na + nb - 1
        wide_output = (min(na, nb) * max(abs(lo), abs(hi)) ** 2) > (1 << 62)

        for block in range(blocks):
            if density >= 1.0:
                a_list = [rng.randint(lo, hi) for _ in range(na)]
                b_list = [rng.randint(lo, hi) for _ in range(nb)]
            else:
                a_list = [rng.randint(lo, hi) if rng.random() < density else 0 for _ in range(na)]
                b_list = [rng.randint(lo, hi) if rng.random() < density else 0 for _ in range(nb)]
                a_list[0] = 1
                b_list[0] = 1

            b_for_poly = list(reversed(b_list)) if mode == 1 else b_list
            ref = flint_convolve_e2e(a_list, b_for_poly)

            ca = (ct.c_int64 * na)(*a_list)
            cb = (ct.c_int64 * nb)(*b_list)
            cout_i64 = (ct.c_int64 * out_len)() if not wide_output else None
            cout_limbs = (ct.c_uint64 * (4 * out_len))() if wide_output else None

            fa = flint.fmpz_poly(a_list)
            fb = flint.fmpz_poly(b_for_poly)

            def run_zig(algo_id):
                if wide_output:
                    return zig_convolve_native_i256(zig_base, ca, na, cb, nb, cout_limbs, out_len, mode, algo_id, 5)
                return zig_convolve_native_i64(zig_base, ca, na, cb, nb, cout_i64, out_len, mode, algo_id, 5)

            chosen_auto, num_primes = run_zig(ALGOS["auto"])
            cases = {
                "zig_auto_native": lambda: run_zig(ALGOS["auto"]),
                "zig_direct_native": lambda: run_zig(ALGOS["direct"]),
                "zig_ntt_native": lambda: run_zig(ALGOS["ntt"]),
                "flint_native": lambda: fa * fb,
                "flint_e2e": lambda: flint_convolve_e2e(a_list, b_for_poly),
                "gmpy2_kronecker_e2e": lambda: gmpy2_kronecker(a_list, b_for_poly),
            }
            if max(na, nb) <= 8192 and not wide_output:
                cases["zig_karatsuba_native"] = lambda: run_zig(ALGOS["karatsuba"])
                cases["zig_kronecker_native"] = lambda: run_zig(ALGOS["kronecker"])
            if max(na, nb) >= 4 * min(na, nb):
                cases["zig_ola_native"] = lambda: run_zig(ALGOS["ntt_overlap_add"])
            if max(na, nb) <= 4096 and mode == 0:
                cases["sympy_packed_e2e"] = lambda: convolution_int(a_list, b_list)
                if max(na, nb) <= 1024:
                    # SymPy dup_mul uses highest-degree-first representation!
                    a_rev = list(reversed(a_list))
                    b_rev = list(reversed(b_list))
                    cases["sympy_dup_mul_e2e"] = lambda: dup_mul(a_rev, b_rev, ZZ)

            names = list(cases)
            rng.shuffle(names)
            timings = {}
            for name in names:
                t0 = time.perf_counter_ns()
                res = cases[name]()
                timings[name] = time.perf_counter_ns() - t0
                if block == 0:
                    if name.startswith("zig_"):
                        got = limbs_to_py_ints(cout_limbs, out_len) if wide_output else list(cout_i64)
                        assert got == ref, f"mismatch {name} on {sc_name}"
                    elif name == "gmpy2_kronecker_e2e":
                        assert res == ref, f"mismatch gmpy2 on {sc_name}"
                    elif name == "sympy_packed_e2e":
                        got = list(res) + [0] * (out_len - len(res))
                        assert got == ref, f"mismatch sympy_packed on {sc_name}"

            row = {
                "section": "algorithm_matrix",
                "scenario": sc_name,
                "na": na,
                "nb": nb,
                "density": density,
                "mode": mode,
                "wide_output": wide_output,
                "num_primes": num_primes,
                "auto_algo": chosen_auto,
                "block": block,
                "ns": timings,
            }
            rows.append(row)
            print(json.dumps(row), flush=True)
    return rows


def main():
    os.sched_setaffinity(0, {int(os.environ.get("CPU", "1"))})
    parser = argparse.ArgumentParser()
    parser.add_argument("--zig-base", required=True)
    parser.add_argument("--zig-native", required=True)
    parser.add_argument("--c-ctrl", required=True)
    parser.add_argument("--blocks", type=int, default=5)
    parser.add_argument("--only", choices=["all", "ablation", "matrix"], default="all")
    args = parser.parse_args()

    zig_base = load_zig_lib(args.zig_base)
    zig_native = load_zig_lib(args.zig_native)
    if args.only in ("all", "ablation"):
        run_variant_ablation(zig_base, zig_native, args.c_ctrl, blocks=args.blocks)
    if args.only in ("all", "matrix"):
        run_algorithm_matrix(zig_base, blocks=args.blocks)


if __name__ == "__main__":
    main()
