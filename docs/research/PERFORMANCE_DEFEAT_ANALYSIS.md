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
