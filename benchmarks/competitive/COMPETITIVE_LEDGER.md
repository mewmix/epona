# Competitive benchmark ledger

## 0. Validated baseline

Measured main `0bb1b00ac258ea53153d286bd7f38cf4b9c4b6dc` on GIL-enabled CPython 3.12.14, Linux x86_64, AMD EPYC 9V74, pinned to CPU 0, with a two-core container CPU quota. The wheel was built with Zig 0.14.1 and GCC 14.2.0. The worker ran 15 seeded fresh-process blocks. The matrix below is elapsed time in milliseconds for 24 calls, including on-demand attachment or compilation. See the archive for CPU time, paired intervals, memory, per-target hits, and phase-specific timings.

| Mode | Range sum | Affine range | Sequence sum | JSON Schema | JSON decode |
| --- | ---: | ---: | ---: | ---: | ---: |
| Stock CPython | 136.849 | 129.289 | 22.029 | 87.037 | 1.909 |
| Installed, disabled | 134.477 | 129.306 | 21.839 | 87.309 | 1.981 |
| Tier 1 | 130.106 | 131.183 | 22.341 | 87.577 | 1.867 |
| Tier 2 | 140.838 | 130.376 | 22.353 | 4.245 | 1.951 |
| Tier 3 | 99.671 | 105.103 | 31.389 | 101.382 | 22.023 |
| All, compiler-free | 155.514 | 148.597 | 30.132 | 4.552 | 22.146 |
| All, cold JIT | 100.357 | 105.527 | 31.254 | 4.523 | 22.538 |
| All, warm JIT | 5.525 | 4.150 | 9.278 | 4.310 | 1.843 |
| All, fresh-process persistent cache | 30.954 | 29.820 | 31.070 | 4.593 | 21.719 |
| All, cold Zig toolchain | 3541.347 | — | — | — | — |

- **Correctness.** All 76 tests passed and the stripped-PATH compiler-free wheel smoke test verified native dispatch and fallback. Every worker result matched the stock digest. Baseline range JIT recorded 23 native calls out of 24 with the test thresholds. The native sequence kernel also recorded 23 hits in compiler-free mode. Both compiler-free range loops and the JSON decoder recorded zero native target calls. JSON Schema recorded 6,144 Tier 2 hits per 24 calls.
- **Cache lifecycle.** The range sum median process wall time was 180.646 ms stock, 149.720 ms cold JIT, 156.339 ms including warm-up, and 76.800 ms with an existing artifact and no installed compiler. With a wholly cold Zig toolchain it took 3,588.340 ms. The sequence kernel uses no persistent JIT artifact. Its warm lifecycle row represents an already attached precompiled kernel.
- **Hardware and memory.** The container lacks `perf`. An independent Linux `perf_event_open` test for retired instructions, cycles, cache misses and branch misses returned `EPERM` for every event. Native allocation events are unavailable. The archive retains process and child peak RSS, tracemalloc memory and positive live-block differences, glibc heap snapshots and child CPU. The instrumented worker separately records target native time.
- **Legacy reproduction.** The unchanged legacy suite completed its parity and native-hit checks. Measured time-weighted coverage was 52.12%, and scalar dispatch was 47.3 ns stock and 54.8 ns accelerated. The historical run used a different CPython build and runner. This host lacked the optional Numba/Cython environments for the legacy comparator rows.
- **Retained unsuccessful trial.** The first harness smoke run configured `enable_zig_jit=False` when reading the artifact cache. It produced zero hits with `[missing_compiler]` because the configuration disables manifest lookup. The measured configuration enables manifest reads while removing the Zig package and executable search path. The corrected worker asserts a manifest hit for the baseline range control.

[Paired samples and telemetry](results/main-0bb1b00-cp312-linux-x86_64.json.gz) · [Legacy suite](results/main-0bb1b00-legacy.json) · [Counter probe](results/main-0bb1b00-hardware-counters.txt)
