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
