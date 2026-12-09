# Epona mathematical frontier

Repository baseline `0bb1b00ac258ea53153d286bd7f38cf4b9c4b6dc` passed the wheels and regression workflow. The campaign uses `perf/mathematical-frontier`. [Validated main run](https://github.com/mewmix/epona/actions/runs/48173697429)

## Existing frontier

- **Tier 1** ships Zig SIMD hexadecimal, byte classification, XOR, histogram and numeric primitives. CPython C functions already have fast dispatch. The empirical ledger records a rejected Python wrapper for `binascii`. Epona retains explicit compositions and native batch APIs.
- **Tier 2** interprets compiled schema descriptors, records validation provenance, and defers field boxing in binary records. JSON Schema participates in transparent execution. Rust-backed Pydantic overrides remain opt-in.
- **Tier 3** lifts version-aware bytecode to a typed CFG, fuses integer list comprehensions, folds constants, streams suitable sequence representations and inlines guarded leaves. It recognizes several complete structural kernels and otherwise generates Zig with checked arithmetic, a persistent cache, and conservative replay. It retains semantic facts about exact Python objects and iterators that LLVM cannot derive after lowering.
- **Zig and LLVM** already provide reciprocal constant division, loop and vector optimizations, Eisel–Lemire floating-point parsing and Ryū formatting. Inspect the emitted native code before proposing a duplicate pass.
- **CPython** already uses compact integers, optimized bigint multiplication, GCD, integer square root, modular exponentiation and inverse, adaptive stable sorting, pre-sized join and native JSON scanning. Its built-in float sum differs across supported versions.

[Architecture](../ARCHITECTURE.md) · [Previous optimization ledger](../../benchmarks/empirical/OPTIMIZATION_LEDGER.md) · [Algorithm provenance](ALGORITHM_PROVENANCE.md)

## Research order

The order below is provisional until application profiles quantify eligible execution time. Exact range reductions have the clearest recoverable cost on the measured diagnostic loops. Production exposure remains unquantified.

1. Verify compiler-free affine range reduction over a complete typed CFG. Contrast linear stock and JIT loops with the constant operation count of the closed form.
2. Profile affine floor sums and modular affine recurrences. Admit only complete pure loops with a proved type, range and exception contract. Collect scaling and crossover data before adoption.
3. Find per-element bounds or overflow checks that survive LLVM in existing native frames. Reuse range facts in the typed IR and use a bounded proof with an unchanged path when facts are missing.
4. Profile repeated parse and materialization boundaries. Prefer avoiding an intermediate over adding another isolated SIMD primitive. Verify exact parser behavior across all supported interpreters.
5. Establish profile-backed time budgets before general polyhedral scheduling, AI-discovered sorting and exact matrix kernels, or equality saturation.

See [competitive baseline and procedure](../../benchmarks/competitive/README.md) and [defeat analysis](PERFORMANCE_DEFEAT_ANALYSIS.md) for measurements and pending evidence.

## Compiler-free affine range reduction

A complete four-block typed CFG can reduce an integer accumulator over `range(start, stop, step)` when each update adds `scale*i+bias`. Start, stop, step, scale, bias and seed may be exact i64 arguments or literals. The matcher checks every instruction and the unique return value. It rejects other loop effects, exits, uses of the final iterator variable and unguarded dependencies.

For a nonempty interval, let `n = 1 + (abs(stop-start)-1)//abs(step)` and `last = start+(n-1)*step`. Pairing the endpoints gives `sum(i)=n*(start+last)//2`. When `n` is even, halve it first. Otherwise `last-start` is even and `start+last` can be halved exactly. With signed 64-bit endpoints, `n < 2**64` and every term has magnitude at most `2**63`, so the index sum fits signed 128 bits. Scaling, bias accumulation and seed fit signed 256 bits. Results beyond i64 go through the CPython Stable ABI hexadecimal constructor, which preserves the exact Python result independently of decimal conversion settings.

The compiler checks the canonical CPython `range` type and watches global and builtin bindings for invalidation. The cache manifest version advances so old artifacts and cached rejections cannot bypass the new eligibility checks. Zero steps, unsupported operand representations, and general empty ranges replay in CPython before observable effects. This preserves exact exceptions and the identity of the original accumulator on empty input. The direct zero-seeded unit-stride kernel can return the cached Python zero for an empty interval.

The fixed-width native path uses a constant number of arithmetic operations in trip count, with bounded boxing work in the result width. Stock CPython and previously generated Zig code visit each term. Independent detection for unbounded Python inputs remains a research item. [Paired lifecycle and scaling results](../../benchmarks/competitive/COMPETITIVE_LEDGER.md)

## Euclidean affine floor sums

The matcher also accepts a pure update `total += (scale*i+bias)//divisor` with an invariant exact integer divisor. Substitute `i=start+step*k`, and negate numerator and divisor together when the divisor is negative. The target sum is now `F(n,m,a,b) = sum((a*k+b)//m for k in range(n))` with positive `m`.

Write `a = m*q_a + a_r` and `b = m*q_b + b_r` with residues in `[0,m)`. The quotient terms contribute `q_a*n*(n-1)//2 + q_b*n`. For the residue terms let `a_r*n+b_r = m*t+r`. The contribution is zero if `t=0`. Otherwise `a_r>0`. For each height `j=1..t`, the number of contributing indices is `n-ceil((m*j-b_r)/a_r) = floor((m*(t-j)+r)/a_r)`. Summing in reverse height order gives `F(t,a_r,m,r)`. The next modulus is strictly smaller and the subsequent positive moduli follow the Euclidean algorithm.

The widened wheel supports all exact i64 inputs with nonzero step and divisor. The positive modulus is at most `2**63`, `n < 2**64`, and the substituted signed coefficients fit i128. The normalized height fits u128. Every normalized term is at most its index, so the residual is below `2**127`. The signed quotient contributions have magnitude below `2**254` combined and the complete exact result fits i256. For a wide numerator the division first divides the high word, then shifts each bit of the low word into the bounded remainder. The remainder before each shift is below the divisor, so the shifted value fits u64. A word-sized numerator uses native division and power-of-two divisors can use a shift and mask.

Wider Python arguments use the stock loop. Empty ranges replay with the original seed, including when the unused divisor is zero. Nonempty zero divisors and zero range steps replay at the original exception point. The fixed-width algorithm takes logarithmically many Euclidean steps in the modulus with a bounded cost per wide division, independent of a linear scan in the trip count. [Provenance](ALGORITHM_PROVENANCE.md#exact-integer-arithmetic)
