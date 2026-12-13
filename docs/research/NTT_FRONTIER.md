# Exact Convolution and NTT Frontier (Campaign A)

**Branch**: `research/ntt-frontier` · **Baseline**: `2e8b00c` (`research/merged-runtime-score`)

This study ports the benchmark-only C NTT control (`ntt_control.c`) to Zig (`native/ntt.zig`), systematically ablates modular arithmetic and radix/SIMD butterfly designs, adds exact multi-prime CRT reconstruction with proven coefficient bounds for unequal-length signed polynomials and arbitrary output lengths, compares Direct, Karatsuba, Kronecker substitution, Overlap-Add, and NTT against FLINT, GMP, SymPy, CinderX, and PyPy, and extends Epona's existing Tier 3 bytecode-witness recognition (`src/epona/tier3/convolution.py`) without introducing a separate compiler.

## Host Environment

- **OS / CPU**: Linux 6.18.65 x86-64, Intel Xeon @ 2.30 GHz (2 vCPUs, AVX2/FMA/BMI2), pinned to CPU 1 (`sched_setaffinity`)
- **Toolchains**: Zig `0.14.1` (`-O ReleaseFast -mcpu=baseline` for portable `_epona_core.abi3.so`; `-mcpu=native` benchmarked separately), GCC `13.3.0` (`-O3`), `libgmp 6.3.0`
- **Runtimes & Libraries**: CPython `3.12.16`, CPython `3.14.10`, CinderX `2026.11.23.0` (auto JIT), PyPy `8.0.1` (`3.11.17`), `python-flint 0.9.0`, `gmpy2 2.3.2`, `sympy 1.14.0`

## 1. Prime Set and Proven CRT Bounds

All six NTT-friendly primes satisfy $p_r < 2^{30}$ (guaranteeing $4 p_r < 2^{32}$, so lazy `[0, 4p)` radix-4 and Shoup intermediates never overflow `u32`) and $2^{23} \mid (p_r - 1)$ (supporting transform sizes up to $N = 2^{23} = 8,388,608$):

| Index | Prime $p_r$ | Factorization | Primitive Root $g_r$ | Cumulative Modulus $M_{r+1}$ (bits) | Exact Signed Capacity $|c[k]|$ |
|---:|---:|---|---:|---:|---|
| 0 | `998,244,353` | $119 \cdot 2^{23} + 1$ | 3 | 30 | $< 4.99 \times 10^8$ (`i64`) |
| 1 | `897,581,057` | $107 \cdot 2^{23} + 1$ | 3 | 60 | $< 4.48 \times 10^{17}$ (`i64`) |
| 2 | `880,803,841` | $105 \cdot 2^{23} + 1$ | 26 | 90 | $< 3.95 \times 10^{26}$ (`i128`) |
| 3 | `754,974,721` | $45 \cdot 2^{24} + 1$ | 11 | 119 | $< 2.98 \times 10^{35}$ (`i128`) |
| 4 | `645,922,817` | $77 \cdot 2^{23} + 1$ | 3 | 149 | $< 1.92 \times 10^{44}$ (`i256`) |
| 5 | `469,762,049` | $7 \cdot 2^{26} + 1$ | 3 | 177 | $< 9.04 \times 10^{52}$ (`i256`) |

For inputs $a \in \mathbb{Z}^{n_a}$, $b \in \mathbb{Z}^{n_b}$ with $A = \max |a_i|$, $B = \max |b_j|$, and non-zero counts $\text{nnz}_a, \text{nnz}_b$, every linear/cross-correlation coefficient satisfies $|c[k]| \le \min(\text{nnz}_a, \text{nnz}_b) \cdot A \cdot B$ (and cyclic convolution of period $M$ scales by at most $\lceil (n_a + n_b - 1) / M \rceil$, capped at $\text{nnz}_a \cdot \text{nnz}_b$). Unique reconstruction selects the smallest $k \in \{1..6\}$ with $M_k > 2 \cdot \text{bound}$ (signed) or $M_k > \text{bound}$ (nonnegative) using Garner's algorithm. Because $M_6 \approx 2^{176.9} > 2 \cdot 2^{23} \cdot (2^{63})^2 = 2^{150}$, every `i64` input convolution up to the full $2^{23}$ transform limit reconstructs uniquely in `i256`.

## 2. Modular Arithmetic, Radix-4, Twiddle Caching, and SIMD Ablation

Five shuffled blocks per length, median native execution time in **µs** (1-prime nonnegative 7-bit control matching `ntt_control.c`, twiddle cache warmed):

| $n$ | C Direct (`u8`) | C NTT (`ntt_control.c`) | Zig Direct (`i64`) | Zig Scalar `% P` | Zig Barrett R2 | Zig Mont R2 | Zig Shoup R2 | Zig Shoup R4 | Zig Shoup R4 SIMD (`baseline`) | Zig Shoup R4 SIMD (`AVX2`) |
|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 64 | 5.1 | 18.1 | 8.6 | 17.4 | 12.5 | 9.7 | 10.8 | 9.5 | 9.0 | **8.8** |
| 256 | 15.8 | 72.2 | 57.6 | 56.4 | 39.2 | 22.2 | 24.8 | 23.8 | 21.8 | **17.6** |
| 1,024 | 195.5 | 407.0 | 833.0 | 220.0 | 159.8 | 83.7 | 94.6 | 76.3 | 76.3 | **58.0** |
| 2,048 | 739.5 | 856.5 | 3,019.4 | 449.1 | 336.8 | 161.4 | 184.2 | 180.9 | 165.3 | **135.9** |
| 4,096 | 2,931.9 | 1,918.2 | 13,008.4 | 983.4 | 730.4 | 350.5 | 376.6 | 351.0 | 327.9 | **243.9** |
| 8,192 | 12,079.2 | 4,042.0 | 51,702.4 | 2,116.1 | 1,549.5 | 709.6 | 797.2 | 804.4 | 708.4 | **612.5** |
| 16,384 | 48,406.3 | 8,748.2 | 211,773.6 | 4,433.3 | 3,227.3 | 1,471.5 | 1,638.3 | 1,492.1 | 1,381.6 | **1,141.0** |
| 32,768 | 193,055.4 | 18,431.5 | 788,879.7 | 9,424.7 | 6,809.1 | 2,971.6 | 3,353.8 | 3,272.6 | 3,068.4 | **2,582.9** |

**Key findings**:
- Eliminating bit-reversal via DIF forward + DIT inverse with precomputed twiddles and branchless lazy `[0, 2P)` Shoup/Montgomery arithmetic delivers **6.01×** (`-mcpu=baseline`, 3.07 ms vs 18.43 ms) and **7.14×** (`-mcpu=native` AVX2, 2.58 ms vs 18.43 ms) speedup over `ntt_control.c` at $n = 32,768$.
- The native direct-vs-NTT crossover drops from $n = 4,096$ (`ntt_control.c`) down to $n = 256$ (`21.8 µs` vs `57.6 µs` for `i64` direct).
- On portable `-mcpu=baseline` (SSE2, lacking SSE4.1 `pmulld`), scalar Montgomery radix-2 (`2.97 ms`) and `@Vector(4, u32)` Shoup radix-4 (`3.07 ms`) are within 3%, whereas on AVX2 (`-mcpu=native`), SIMD Shoup radix-4 pulls ahead by 16% (`2.58 ms`).

## 3. Algorithm Matrix & Native Library Comparison (FLINT, GMP, SymPy)

Medians over 5 shuffled blocks (**µs**), all compiled portable `-mcpu=baseline` (`_epona_core` configuration). Every single scenario verified bit-exact against `flint.fmpz_poly`.

### Native Kernel Comparison (Zig Adaptive vs Native C-GMP Kronecker vs FLINT `fmpz_poly`)

| Regime | $n$ | Zig Auto (`baseline`) | Native C-GMP Kronecker | FLINT `fmpz_poly` | GMP / Zig | FLINT / Zig |
|---|---:|---:|---:|---:|---:|---:|
| `u7` (1 prime) | 256 | 20.4 µs | 24.8 µs | 16.8 µs | 1.21× | 0.82× |
| `u7` (1 prime) | 1,024 | **70.7 µs** | 105.8 µs | 90.5 µs | 1.50× | 1.28× |
| `u7` (1 prime) | 4,096 | **309.7 µs** | 748.0 µs | 526.3 µs | 2.42× | 1.70× |
| `u7` (1 prime) | 16,384 | **1,384.8 µs** | 4,121.0 µs | 2,573.2 µs | 2.98× | 1.86× |
| `u7` (1 prime) | 32,768 | **3,459.4 µs** | 7,994.8 µs | 5,896.4 µs | 2.31× | 1.70× |
| `i16` signed (2 primes) | 1,024 | **170.4 µs** | 261.3 µs | 221.4 µs | 1.53× | 1.30× |
| `i16` signed (2 primes) | 4,096 | **659.1 µs** | 1,334.2 µs | 1,074.0 µs | 2.02× | 1.63× |
| `i16` signed (2 primes) | 16,384 | **2,833.6 µs** | 6,252.3 µs | 5,203.3 µs | 2.21× | 1.84× |

### Multi-Regime Matrix (Width, Sparsity, Skew, Correlation)

| Scenario | Primes | Auto Pick | Zig Auto | Zig Direct | Zig Karatsuba | Zig Kronecker | Zig NTT | FLINT Native | FLINT E2E | `gmpy2` Kron E2E | SymPy Packed |
|---|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `dense_u7_64` | 1 | Direct | **10.3** | 17.5 | 17.9 | 20.6 | 12.4 | 8.2 | 59.7 | 186.7 | 244.5 |
| `dense_u7_1024` | 1 | NTT | **144.0** | 847.4 | 708.5 | 234.1 | 147.5 | 123.2 | 1,068.8 | 3,137.7 | 5,048.4 |
| `signed_i32_4096` | 3 | NTT | **1,390.2** | 22,335.6 | — | — | 1,318.4 | 2,750.2 | 11,259.9 | 17,034.9 | 67,196.3 |
| `signed_i32_16384` | 3 | NTT | **5,465.3** | 355,773.3 | — | — | 5,968.0 | 10,262.4 | 43,280.2 | 69,158.6 | — |
| `signed_i60_4096` | 5 | NTT | **2,505.2** | 45,668.9 | — | — | 2,519.2 | 3,732.8 | 12,695.0 | 19,155.0 | 103,953.9 |
| `sparse_1pct_4096` | 1 | Sparse Dir | **50.0** | 126.9 | 1,959.1 | 1,210.0 | 302.0 | 928.3 | 4,385.0 | 13,389.5 | 34,681.0 |
| `sparse_5pct_4096` | 1 | Sparse Dir | **109.6** | 255.2 | 3,135.5 | 1,566.5 | 323.8 | 905.0 | 4,427.5 | 13,881.0 | 35,698.5 |
| `sparse_1pct_16384` | 1 | Sparse Dir | **189.5** | 185.5 | — | — | 1,565.9 | 3,676.5 | 17,165.3 | 54,617.7 | — |
| `skewed_64x16384` | 1 | Direct | **950.9** | 963.0 | — | — | 1,428.6 | 1,161.1 | 8,153.2 | 28,287.6 | — |
| `skewed_256x32768` | 1 | Overlap-Add | **1,976.1** | 7,118.1 | — | — | 3,279.8 | 2,713.1 | 17,335.6 | 57,971.0 | — |
| `skewed_512x32768` | 2 | Overlap-Add | **3,738.0** | 12,571.4 | — | — | 6,083.5 | 2,917.1 | 15,955.1 | 53,702.4 | — |
| `correlate_4096` | 2 | NTT | **684.7** | 52,228.7 | 5,755.1 | 1,802.6 | 673.9 | 932.6 | 4,181.3 | 13,643.4 | — |

**Algorithmic observations**:
- **Compact-pair sparse direct** (`O(nnz_a * nnz_b)` when both operands have density $< 15\%$) outperformed single-pass outer-skip direct by **12.4×** on `sparse_1pct_16384` (`2,358 µs -> 189.5 µs`) and beat FLINT native by **19.4×**.
- **Overlap-Add NTT** outperformed single-transform NTT by **1.66×** on `skewed_256x32768` (`1.98 ms` vs `3.28 ms`) and **1.63×** on `skewed_512x32768` (`3.74 ms` vs `6.08 ms`).
- **Pure-Zig Kronecker** beat Karatsuba (`234 µs` vs `708 µs` at `n=1024`) and beat `gmpy2` Python Kronecker by **13.4×**, but never beat Zig NTT for dense lengths $\ge 256$; the adaptive selector therefore chooses Direct (small/sparse/narrow-skew), Overlap-Add NTT (large skewed), or Multi-Prime NTT (large dense).

## 4. Complete-Process & Cross-Runtime Qualification (Tier 3 Integration)

`src/epona/tier3/convolution.py` extends Epona's existing bytecode-witness Tier 3 recognizer to attach a zero-Python-frame Limited-API direct C-ABI capsule (`core.make_convolve_kernel`) on Call 1 for verified nested-loop linear convolution, all-lag cross-correlation, truncated/cyclic convolution, and **unchanged upstream `sympy.discrete.convolutions.convolution_int`**.

Five randomized fresh-process blocks pinned to CPU 1 (`ntt_e2e_qualify.py`), all output SHA-256 digests identical across engines:

| Workload | $n$ | Engine | First (ms) | Warm (ms) | Complete Process (ms) | Peak RSS (MiB) | Native Hits |
|---|---:|---|---:|---:|---:|---:|---:|
| `poly_mul` (unmodified) | 2,048 | Stock CPython 3.14 | 398.99 | 400.80 | 1,270.05 | 21.8 | 0 |
| `poly_mul` (unmodified) | 2,048 | CinderX 3.14 | 565.89 | 443.82 | 1,564.81 | 34.8 | 3 (JIT) |
| `poly_mul` (unmodified) | 2,048 | PyPy 3.11 | 20.98 | 17.63 | 261.56 | 89.9 | 0 |
| `poly_mul` (explicit API) | 2,048 | FLINT `fmpz_poly` | 1.63 | 1.20 | 132.41 | 37.7 | — |
| `poly_mul` (unmodified) | 2,048 | **Epona 3.14 (pre)** | **2.40** | **0.52** | **102.30 (12.41×)** | **29.1** | **3/3** |
| `correlate_full` (unmodified) | 2,048 | Stock CPython 3.14 | 515.55 | 502.60 | 1,621.24 | 21.8 | 0 |
| `correlate_full` (unmodified) | 2,048 | CinderX 3.14 | 729.62 | 574.36 | 1,991.39 | 34.7 | 3 (JIT) |
| `correlate_full` (unmodified) | 2,048 | PyPy 3.11 | 22.09 | 19.52 | 264.52 | 90.0 | 0 |
| `correlate_full` (unmodified) | 2,048 | **Epona 3.14 (pre)** | **3.62** | **0.56** | **100.42 (16.14×)** | **29.3** | **3/3** |
| `sympy.convolution_int` | 4,096 | Stock CPython 3.14 | 30.04 | 29.43 | 660.75 | 77.4 | 0 |
| `sympy.convolution_int` | 4,096 | CinderX 3.14 | 57.16 | 35.61 | 1,662.55 | 116.5 | 46 (JIT) |
| `sympy.convolution_int` | 4,096 | PyPy 3.11 | 110.43 | 92.40 | 1,446.95 | 137.9 | 0 |
| `sympy.convolution_int` | 4,096 | **Epona 3.14 (pre)** | **3.72** | **1.02** | **595.21 (1.11×)** | **80.1** | **3/3** |
| `sympy.convolution_int` (`i32`) | 4,096 | Stock CPython 3.14 | 49.81 | 48.25 | 730.37 | 78.0 | 0 |
| `sympy.convolution_int` (`i32`) | 4,096 | **Epona 3.14 (pre)** | **5.16** | **1.78** | **616.15 (1.19×)** | **81.1** | **3/3** |
| `sympy.convolution_int` (short) | 1,024 | Stock / Epona 3.14 | 4.70 / 2.48 | 4.00 / 0.21 | 579.90 / 616.16 (0.94×) | 76.3 / 79.0 | 0 / 5 |
| `control_tiny` (declined) | 8 | Stock / Epona 3.14 | 0.011 / 0.018 | 0.006 / 0.006 | 87.41 / 97.17 (0.90×) | 21.5 / 26.0 | 0 / 0 |
| `control_float` (fallback) | 128 | Stock / Epona 3.14 | 1.197 / 2.673 | 1.115 / 1.103 | 90.48 / 104.90 (0.86×) | 21.5 / 28.2 | 0 / 0 |
| `control_bigint` (fallback) | 64 | Stock / Epona 3.14 | 0.647 / 0.626 | 0.606 / 0.607 | 88.99 / 102.19 (0.87×) | 21.4 / 28.3 | 0 / 0 |

## 5. Verification, Caveats, and Adoption Decision

- **Verification**: `zig test native/ntt.zig -lc` (Debug & `ReleaseSafe` — catches every overflow/bounds check), `zig test native/core_simd.zig`, and `pytest tests/test_convolution.py tests/test_eval_hook.py tests/test_p0_safety.py tests/test_indexed_aggregation.py` passed on CPython 3.12 (`test_convolution.py` also verified on CPython 3.14).
- **Honest limitations & negative results**:
  - For tiny or short-lived SymPy processes (`n=1024`, 5 calls), SymPy's ~550 ms import latency outweighs the 19.4× warm kernel gain, resulting in a 0.94× complete-process ratio (`616 ms` vs `580 ms`). Complete-process wins occur cleanly at `n >= 4096` for `convolution_int` (`1.11×–1.19×`) and `n >= 512` for pure-Python nested loops (`2.07×–16.14×`).
  - Inputs with coefficients exceeding signed 64 bits (`int64`), booleans, floats, or `int` subclasses conservatively fall back to CPython via `GUARD_FALLBACK` with zero side effects (`control_float` pays a one-time +1.48 ms Call-1 probe; warm execution matches stock).
  - Unchanged `sympy.polys.densearith.dup_mul` over `gmpy2`/`flint` `ZZ` carries `mpz`/`fmpz` element types rather than exact `int`; preserving exact output dtype leaves `dup_mul` with `ZZ` in CPython/FLINT rather than silently returning `int`.
- **Adoption status**: Kept on experimental branch `research/ntt-frontier`; do not merge automatically until wheel-matrix and full-suite regression gates are run.

## Raw Measurements

Archived under [`benchmarks/competitive/results/ntt-frontier/`](../../benchmarks/competitive/results/ntt-frontier/):
- `baseline_c_ntt.jsonl.gz` — host reproduction of `ntt_control.c`
- `ablation_v1.jsonl.gz` — 6-variant NTT ablation (`-mcpu=baseline` and `-mcpu=native`)
- `algorithm_matrix.jsonl.gz` — 21-scenario matrix across Direct, Karatsuba, Kronecker, NTT, Overlap-Add, FLINT, `gmpy2`, and SymPy
- `gmp_flint_zig.txt` — native C-GMP Kronecker vs FLINT vs Zig NTT
- `e2e_qualify.jsonl.gz` — 5-block fresh-process cross-runtime qualification (CPython 3.12/3.14, Epona, CinderX, PyPy, FLINT)
