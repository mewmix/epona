# Limitations and remaining research

Epona is an experimental accelerator, not a replacement interpreter. CPython remains the semantic authority. Unsupported operations, failed guards and unprofitable specializations fall back to CPython.

## Runtime boundaries

- Ordinary GIL-enabled CPython 3.11–3.15 is supported on the qualified Linux, macOS and Windows wheel targets. Free-threaded CPython, subinterpreters, alternative interpreters and other interpreter versions are not qualified. See [compatibility](COMPATIBILITY.md).
- Prebuilt wheels and compatible cached native artifacts work without Zig. New Tier 3 JIT specializations require Zig 0.14.1. Cold compilation may outweigh savings for short-lived applications.
- There is no on-stack replacement: a hot function must reach an eligible entry again before native dispatch can occur.
- [Guarded unboxed regions](research/UNBOXED_REGIONS.md) currently require CPython 3.12, an outer loop, at most four straight-line helper calls and numeric products of at most eight fields. Dynamic keys, mutable aliases and uncertain result identity decline.
- [Dictionary row projection](research/UNBOXED_REGIONS.md#projecting-dictionary-rows) accepts 128–262,144 rows in one exact list or tuple. It requires exact dictionaries with Unicode-only keys and compact integer values in up to eight requested fields. Missing keys, unsupported layouts and heterogeneous projected values fall back to Python. Sparse filters can still incur initial admission cost.
- Tier 3 supports bounded leaf inlining and self-recursion, not unrestricted interprocedural compilation. General Python heap objects, arbitrary dictionaries, sets and custom class operations are not generally lowered; guarded Tier 1/2 paths may cover specific operations.
- Tier 3 set algebra is limited to eligible repeated scalar-result comprehensions and append loops with exact built-in containers, supported homogeneous keys and integer pair indices. Escaping set results, custom protocols, mixed key families, GC callbacks and insufficient reuse use CPython.
- [Indexed aggregation](research/INDEXED_AGGREGATION.md) requires a complete two-domain function with supported exact builtins. Only verified generator expressions consumed immediately by builtin sum on CPython 3.12+ are eligible. Floats, arbitrary predicates, escaping intermediate lists and batches over 262,144 combined entries are outside this path. Tiny batches can still pay hook and guard overhead.
- [First-call mathematical admission](research/IMMEDIATE_MATH.md) uses size hints. It can miss profitable cases or spend more on recognition than a single short scan would cost. Monitoring a generator body or installing GC callbacks can force fallback.
- PEP 709 inlined list comprehensions require CPython 3.12 or later. CPython 3.11 can fall back for those shapes.
- Direct scripts and Python modules are supported by the CLI; inline `-c` and installed console-entry-point forwarding are not implemented.

## Performance boundaries

- PEP 523 can interfere with CPython's own optimized Python-to-Python call paths. Unsupported code is not guaranteed to execute at stock speed.
- Existing optimized C/Rust extensions, NumPy-backed scalar workloads and very small functions may not benefit from native dispatch. Pydantic single-object overrides are opt-in.
- Startup and compilation costs vary by platform, interpreter, cache state and workload. Lazy imports and profitability gating are implemented; they reduce but do not eliminate overhead.
- Streaming sequence inputs and dense unboxing are implemented. Representation conversion, allocation, input guards and memory bandwidth remain significant for some workloads.
- GIL release and worker pools do not guarantee multicore speedup; scheduling, oversubscription and workload size matter.

For measured regressions, equivalent comparisons, native-hit counts and historical checkpoints, consult the [empirical optimization ledger](../benchmarks/empirical/OPTIMIZATION_LEDGER.md) rather than treating individual benchmark numbers as release-wide guarantees.

## Research directions

- Reduce unsupported-frame and native dispatch overhead.
- Expand compiler-free structural kernel coverage and native-to-native regions.
- Improve IR verification, structured CFG lowering, adaptive sequence representation and compilation latency.
- Qualify free-threaded runtimes and isolated subinterpreters separately, with ownership and concurrency audits.
- Evaluate portable pre-warmed artifact bundles with explicit ABI, target and dependency validation.
