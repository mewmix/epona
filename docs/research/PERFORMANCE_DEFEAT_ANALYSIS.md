# Performance defeat analysis

Measured medians compare identical Python code on validated main, CPython 3.12.14 and Linux x86_64. These recoverable-time estimates refer to 24-call blocks. Large wins on diagnostic loops require separate application validation. [Baseline and raw results](../../benchmarks/competitive/COMPETITIVE_LEDGER.md)

| Rank by measured time gap | Defeat and likely cause | Evidence and next falsifiable test |
| --- | --- | --- |
| 1 | First-use Zig toolchain and compilation | Range sum takes 3,541 ms with a cold toolchain and 100 ms with a shared toolchain cache. Compilation dominates both. A precompiled structural implementation should avoid the native subprocess. Verify zero new Zig artifacts and native target hits. |
| 2 | Inferior algorithm and missing compiler-free coverage | Stock and compiler-free execute linear range sums. Compiler-free loses 19–20 ms to attempted specialization in each diagnostic block. Warm generated loops take 4–6 ms. A closed form could recover that linear work as well as compilation, with native execution under a compiler-free wheel. Measure size scaling against warm JIT and direct mathematical implementations. |
| 3 | Cold rejection overhead on code already implemented in C | JSON decode takes 22.146 ms compiler-free versus 1.909 ms stock. Warm takes 1.843 ms with zero native hits and a paired 95% interval of 0.978–1.091× versus stock. The runtime records rejected module access, keyword calls and exception handling. Delayed optimizer imports and rejection cost are the working hypothesis. Profile imports separately and require near-stock cold execution on more than one C-backed application. |
| 4 | Interpreter dispatch and missed Tier 2 coverage when isolated | Tier 3 alone takes 101.382 ms on JSON Schema versus 87.037 ms stock. Tier 2 takes 4.245 ms. Count coverage by tier and preserve the unsupported Tier 3 row. |
| 5 | Cold native specialization overhead on boxed sequences | Compiler-free sequence sum takes 30.132 ms versus 22.029 ms stock, then runs in 9.278 ms once attached. The initial kernel record reports about 3 ms for lift plus match, with a larger cold gap including lazy imports. Disentangle imports, boxing, refcount traffic and boundary costs before modifying the existing kernel. |

Warm JSON is a negative control with no measured CPU gain. Native and specialized competitors require their own measured rows before further defeat categories can be attributed. Hardware events are unavailable on this host, so cache and branch behavior remain unquantified.

## Affine range follow-up

The warm generic kernel takes about 207–210 ns per call across trip counts from 16 to 262,144. A standalone native Zig formula takes approximately 3.1 ns on native scalars. The native function disassembly shows up to six exact-int guards and CPython integer unboxes, one word division on the range distance, widened multiplication, and final Python boxing. The native ceiling also avoids the PEP 523 transition, argument tuple and operand mapping. These boundaries explain the large ratio on already reducible workloads.

The generic kernel loses on empty and singleton loops (278 ns and 201 ns versus 94 ns and 122 ns stock). Empty intervals replay to preserve the accumulator object. The direct unit-stride zero-seed plan uses the existing capsule dispatch to remove generic operand mapping and handle empty intervals natively. For 1,000-bit bounds and scale, stock enumeration and the guarded fallback both take about 0.74 ms per call; the equivalent hand-written formula takes about 1.5 µs. Extending native exact operands beyond i64 remains a possible application-driven pass.

A separate import-time run of the stock-main JSON decode control attributed 17.6 ms cumulative to the lifter import, including 5.3 ms for dataclasses and 4.7 ms for inspect within it. It recorded zero native target calls. A cheap watch-aware rejection before loading the lifter is a falsifiable next hypothesis. [Import-time trace](../../benchmarks/competitive/results/main-0bb1b00-json-importtime.txt)

Richards is the largest measured remaining gap on the public subset. The compiler-free wheels record zero native hits, about 164 rejections per worker, and a persistent 26–32% slowdown vs stock. Compare an installed frame hook with a disabled runtime and inspect CPython's inlined Python call path before attributing the remaining dispatch cost. [Pyperf comparison](../../benchmarks/competitive/results/pyperformance-comparison.txt)

## Euclidean floor-sum follow-up

The 32-bit prototype's modulus guard displaced an eligible older JIT path. Widening the exact computation recovered the loss for i64 inputs. The widened implementation still loses on very small trip counts and excludes Python operands wider than i64. At 262,144 terms Epona takes 389 ns per call and the native ACL ceiling takes 131 ns. Native source and disassembly show Euclidean quotient/remainder updates on both paths. The Epona path also handles signed Python input conversion, widened accumulators, guards and output boxing. Its 1,000-bit fallback takes approximately 0.94 ms, leaving an identifiable algorithmic opportunity when an actual application warrants bigint-region support. [Paired floor-sum data](../../benchmarks/competitive/COMPETITIVE_LEDGER.md#2-euclidean-floor-sums)

## Integer library crossover

For isolated exact operations, resident GMP and FLINT objects materially outperform CPython on parts of the wide domain. At 16,384 bits, even conversion-inclusive modular inverse is about 65× faster and integer square root about 13.5× faster. Repeated wide input conversions erase the resident win for `divmod` on these operands. A native-resident integer region has greater potential than a generic scalar library wrapper. Adoption requires application exposure, fixed-width and representation guards, and exact CPython failure ordering. [Integer sweep and contract probes](../../benchmarks/competitive/COMPETITIVE_LEDGER.md#3-integer-library-ceilings-and-an-unsuccessful-cold-import-experiment)

The cross-engine diagnostics confirm that PyPy's process-local loop performance is stronger during short repeated batches. Epona's first-call interpretation plus cold lift/match cost dominates its 24-call range blocks despite a flat warm kernel. PyPy's larger startup leaves Epona ahead end-to-end on the two range fixtures. PyPy also wins the timed sequence and JSON blocks, while stock CPython wins their end-to-end measurements. [Cross-engine matrix](../../benchmarks/competitive/COMPETITIVE_LEDGER.md#4-cross-engine-transparent-diagnostics)

## Local Ethereum orchestration

All seven timed Ethereum workflows recorded zero hits. The largest absolute fresh-process loss in this set is Ape calldata, about 139 ms per process including imports and setup, with a 0.910 ms workload gap over 24 calls. Cold import/rejection overhead and unsupported object-heavy orchestration rank above changing ABI algorithms or cryptographic kernels on this evidence. A subsequent pass needs profile and phase attribution across framework imports, parse/decode work and frame dispatch before selecting a transformation. [Ethereum parity and timings](../../benchmarks/competitive/COMPETITIVE_LEDGER.md#7-local-ethereum-orchestration)
