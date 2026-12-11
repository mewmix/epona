# Optimization precedence and platform qualification

The candidate starts at `main` commit `acbac3e`. The independent Windows CPython 3.12 wheel test found that enabling scalar evolution replaced the complete Faulhaber kernel for a sum of squares with an iterative Newton VM plan. The observed warm time changed from 120 ns to 593.12 µs with exact output parity.

Canonicalized IR now reaches complete-kernel recognition before scalar evolution. Only a missed match can reach the local transformation. A successful rewrite can be checked again before lowering. The old experimental manifest namespace is retired so cached decisions cannot mask the corrected order. Prepared sequence rows keep their own checked VM calling convention.

The byte-count matcher accepts a literal or invariant integer argument. The literal capsule passes its prebound integer to the existing SIMD byte counter. Each call reads the current exact bytes or bytearray buffer. Tests cover operand order, out-of-range integer literals, tail lengths, mutations, and subclasses with custom iteration. The same operand normalization serves the existing comparison matchers without changing their supported threshold types.

The experimental JSON bridge now reports native work and fallbacks through Tier 2. Detailed reasons are opt-in. The successful native counters distinguish full encoded documents from individual decoded numeric lexemes. The default setting for native decimal conversion is unchanged. [Counter definitions and evidence](NUMERIC_INTEGRATION.md#runtime-counters-and-dispatch)

## Linux measurements

Five fresh interleaved CPython 3.12.14 process blocks compared stock, current `main`, defaults, individual experimental features, and all three experimental features together. Every candidate process recorded native execution across the timed batch. The candidate recorded `core.direct.poly_range_sum` and `core.direct.count_byte_literal` in each configuration. The table gives median warm call times with all experimental features enabled in both Epona columns. [Paired Linux samples](../../benchmarks/competitive/results/optimization-qualification-linux.json.gz)

| Workload | Stock | Main | Candidate |
| --- | ---: | ---: | ---: |
| Squares, 100,000 terms | 4.06 ms | 972 µs | 156 ns |
| Bitwise loop, 100,000 terms | 7.17 ms | 1.31 ms | 1.34 ms |
| Byte count, 65,536 bytes | 703 µs | 754 µs | 3.74 µs |
| Integer reduction, 65,536 values | 1.26 ms | 89.9 µs | 99.0 µs |

A longer 15-pair run on the two existing paths measured 1.00× warm for reduction and 0.99× for bitwise, with bootstrap intervals of 0.97–1.07× and 0.91–1.02×. The bitwise complete-process ratio was 0.935× in that run. A separate paired import-and-install check with the three flags enabled found nearly identical median installation time, 50.53 ms on main and 50.60 ms on the candidate. The remaining process-time difference is unassigned. [Existing-path confirmation](../../benchmarks/competitive/results/optimization-qualification-unchanged-linux.json.gz) · [Flagged startup check](../../benchmarks/competitive/results/optimization-qualification-startup-linux.json.gz)

The full local suite passed 130 tests. Eleven targeted numeric, scalar and SIMD checks passed with the C extensions under ASan and UBSan. The final Linux wheel passed the expanded compiler-free smoke test and ran literal byte counting through the native kernel in `epona lab`. A separate instrumented build reported 10,009 dynamic VM instructions for `bitwise(1000)` with result parity. A JIT lab run produced an `epona_entry` disassembly.

## Hosted qualification

The combined revision `fd06b9e` passed the existing correctness and empirical regression job and both Windows native suites. Its Windows CPython 3.12.10 measurements paired the candidate and the merge-base control on the same runner. The candidate recorded both expected direct kernels for each option combination. Warm medians below use the combined setting. Wall time uses the high-resolution timer. Windows process CPU time can round to zero for very short batches. [Paired Windows samples](../../benchmarks/competitive/results/optimization-qualification-windows.json.gz) · [First hosted run](https://github.com/mewmix/epona/actions/runs/48687522152)

| Workload | Stock | Main | Candidate | Paired complete-process speedup vs main |
| --- | ---: | ---: | ---: | ---: |
| Squares | 5.02 ms | 906 µs | 203 ns | 1.50× |
| Bitwise loop | 8.82 ms | 1.23 ms | 1.23 ms | 1.00× |
| Byte count | 1.19 ms | 668 µs | 3.75 µs | 1.38× |
| Integer reduction | 1.52 ms | 89.2 µs | 88.4 µs | 1.01× |

The expanded installed-wheel checks exposed an experimental decoder compatibility bug on CPython 3.15. The adapter now supplies the scanner's `array_hook` field and preserves custom array callbacks. A fresh Linux CPython 3.15.2 wheel passed the compiler-free smoke test and six focused codec and structural tests. That repair is the sole code change in the hosted retry. Published release jobs remain restricted to `main`. [Hosted retry](https://github.com/mewmix/epona/actions/runs/48688138762)

The corrected Windows run again passed parity and native selection in each configuration across 160 workers. With all flags enabled, median squares time went from 1.08 ms on main to 225 ns, and literal byte counting went from 763 µs to 4.53 µs. Median paired whole-process speedups were 1.59× and 1.45× respectively. Bitwise and reduction were within 3% in warm and complete-process comparisons. The hosted empirical regression gate also passed on the corrected revision, with 4.96 ms startup overhead against 4.85 ms on its control and an 11.55 ms gate limit. [Corrected Windows samples](../../benchmarks/competitive/results/optimization-qualification-windows-retry.json.gz)
