# zigaccel — Generalized Transparent Zig Accelerator for CPython

`zigaccel` is a generalized, transparent native acceleration runtime for CPython powered by Zig. Existing Python applications and third-party packages benefit from native Zig execution **without source modifications, decorators, manual type annotations, or replacing the CPython interpreter**.

Built on the architectural research and empirical findings of [`ape-zig-research`](https://github.com/mewmix/ape-zig-research), `zigaccel` generalizes runtime schema specialization, provenance tracking, lazy deferred materialization, and guarded fallback into a three-tier hybrid runtime featuring automatic profile-guided hot-path compilation via CPython's PEP 523 evaluation-frame hook.

## Key Features

- **Three Complementary Execution Tiers**:
  - **Tier 1 (Native Kernel Substitution & Composition)**: Generalized registry with package/version compatibility guards (`packaging`), import-time interception (`sys.meta_path`), zero-copy Python buffer protocol (`Py_buffer`), GIL-free `std.Thread.Pool` batch kernels, and native kernel composition.
  - **Tier 2 (Generalized Runtime Schema Specialization)**: Flat-arena recursive `SchemaNode[]` descriptor engine (`_zigaccel_core.abi3.so`) supporting `int` (with arbitrary-precision fallback), `float`, `bool`, `str` (with O(1) `VerifiedStr` provenance), `bytes`, `None`, `list`, `tuple`, `dict`, `Optional`, `Union`, `TypedDict`, `@dataclass`, Pydantic v2 models, transparent `jsonschema` acceleration, generalized **binary protocol layouts (`BinaryLayout` + `LazyRecord`)**, and fused zero-allocation `filter_sum` / `batch_sum_field` aggregations.
  - **Tier 3 (Automatic Hot-Path Compilation)**: CPython 3.12 PEP 523 `_PyInterpreterState_SetEvalFrameFunc` hook with `PyUnstable_Code_GetExtra`, fine-grained `PyDict_Watch` / `PyType_Watch` / closure-cell guards, CPython bytecode → Typed SSA/CFG IR lifter (no source files needed), comprehension-to-scalar fusion (`sum([expr for x in xs if pred])` eliminating intermediate lists), verified structural precompiled kernel matching, representation-aware PICs, per-namespace dependency epochs, compact cold-code metadata, and cost-based compilation admission, header-free Zig 0.14 codegen, content-addressed LRU `.so` disk cache, and Polymorphic Inline Caching (PIC).
- **Mandatory Semantic Correctness**: Explicit guards for exact types (`bool` vs `int`), `i64` overflow (clean deopt to Python arbitrary-precision `int`), Python floor division/modulo, divide-by-zero, negative & out-of-bounds indexing, recursion depth (`RecursionError`), global/builtin/closure mutations, and zero re-execution after externally observable side effects.

## Quickstart

```bash
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python ziglang==0.14.1
.venv/bin/python native/build_native.py
uv pip install --python .venv/bin/python -e .
```

### CLI Usage (Zero Application Modifications)

```bash
# Run an unmodified Python script with automatic hybrid acceleration
uv run zigaccel run app.py
uv run zigaccel --auto app.py
uv run zigaccel run --stats app.py

# Profile hot call sites and observed argument types
uv run zigaccel profile app.py

# Analyze which functions are eligible for Tier 3 specialization (and why others are not)
uv run zigaccel analyze app.py

# Differential parity verification: stock CPython vs zigaccel
uv run zigaccel verify app.py

# Module execution
uv run python -m zigaccel -m some_package
```

### Programmatic Activation

```python
import zigaccel

zigaccel.install()   # Idempotent; also works as a context manager: `with zigaccel.install():`
# ... unmodified application / third-party package code runs here ...
print(zigaccel.stats())
zigaccel.uninstall()
```

## Empirical performance

These are recorded checkpoint measurements on Linux x86_64, CPython 3.12.16 and Zig 0.14.1, not universal application speedups or a single full-suite run at the branch tip. See the [optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md) for configurations, raw measurements, limitations and correctness evidence.

### Zero-JIT native execution (Pass 6)

Structural IR matching recognizes integer builtin sums, typed sum loops, zip dot products, filtered integer reductions, enumerate early-exit searches, and byte counting. Eligible kernels execute with new Zig JIT compilation disabled:

```python
with zigaccel.install(enable_zig_jit=False):
    # Existing application code; native extensions must already be built.
    ...
```

| Workload | Stock CPython | zigaccel | Speedup |
| --- | ---: | ---: | ---: |
| Byte count, 51.2 KB | 1.068 ms | ~1.4 µs | **771.7×** |
| Search first element, 100k list | 129.54 ns | 120.22 ns | 1.08× |
| Search middle | 999.34 µs | 280.58 µs | 3.56× |
| Search last | 1,962.91 µs | 610.92 µs | 3.21× |
| Search absent | 2,018.70 µs | 561.17 µs | 3.60× |
| Full-scan integer sum, 100k | 4,807.86 µs | 1,148.99 µs | 4.18× |

The full-scan JIT sum achieved 6.32× but cost approximately 210 ms to compile. The portable precompiled path avoids compilation but pays per-element Python C API conversion. Four-element callable vs capsule dispatch was effectively unchanged (323.6 vs 323.5 ns). Reported byte-count speedup uses unrounded timings.

### Runtime improvements

| Metric | Before | After | Checkpoint |
| --- | ---: | ---: | --- |
| All-tier import + install | 65.759 ms | 11.235 ms | Pass 5, fresh subprocesses; 5.85× |
| Native cold metadata heap, 500 code objects | 288,000 B | 16,736 B | Pass 2; 94.2% reduction |
| Static instructions in eval-frame symbol | 890 | 114 | Pass 2; not dynamic instruction count |
| Alternating int/float lists | 78.76 ms | 16.90 ms | Pass 3; 4.66× |
| Inlined dependency dispatch | 310.3 ns | 293.1 ns | Pass 4 |
| Tiny helpers, ungated vs gated JIT | 9,258.3 ms | 6.45 ms | Pass 5; stock was 0.072 ms |
| Warm artifact attachment | 3.101 ms | 0.082 ms | Earlier manifest checkpoint; 37.83× |

The earlier warm attachment benchmark reused runtimes within a process. Installed PEP 523 hooks may inhibit CPython's inline Python-to-Python calls even for unsupported code. Profitability gating reduces compilation waste, not all hook overhead.

### Full-suite campaign baseline (Pass 0, before Passes 1–6)

Randomized seven-round medians; see the ledger for native hit counts and fallback details.

| Workload | Stock (ms) | zigaccel (ms) | Speedup |
| --- | ---: | ---: | ---: |
| Bytes FNV-1a, 51 KB | 10.891 | 0.079 | 137.54× |
| Leibniz pi, 200k | 27.458 | 0.430 | 63.86× |
| ASCII digit sum, 38 KB | 4.711 | 0.077 | 61.50× |
| Spectral step, 250 | 19.314 | 0.509 | 37.95× |
| jsonschema validation, 1k | 87.766 | 2.463 | 35.64× |
| Prime sieve, 100k | 13.102 | 0.574 | 22.82× |
| Recursive Fibonacci, 30 | 208.891 | 14.623 | 14.29× |
| Integer comprehension, 50k | 2.106 | 0.457 | 4.61× |
| Zip dot, 50k | 2.885 | 0.739 | 3.90× |
| colorsys RGB to HSV, 50k | 75.107 | 27.065 | 2.78× |
| haversine, 20k | 27.261 | 25.274 | 1.08× |
| utm with NumPy, 5k | 237.163 | 253.988 | **0.93×** |

The ledger reports 12.30× geometric mean across these twelve transparent workloads, 57.53% time-weighted native coverage and 99.99% call-count coverage. These figures describe this benchmark set, not arbitrary Python programs. A rejected float builtin-sum benchmark had no native hits and is excluded from the acceleration table.

Equivalent explicit Tier 1/2 API comparisons: binary fused aggregation 5.10×, binary dictionary decoding 1.44×, batch unhex 1.31×, record filter/sum 1.21×, Pydantic batch dictionary validation 1.11×, Pydantic model construction 0.95×. The single-item Pydantic override remains opt-in. These replace historical inequivalent comparisons.

## Correctness and compatibility

The campaign adds exact mixed int/float comparisons, buffer and GIL lifetime safeguards, descriptor validation, stale-compilation revalidation, frame ownership safeguards, runtime generations, representation-aware PICs, per-namespace dependency invalidation and bounded compilation profitability. The ledger records a sanitizer/ReleaseSafe checkpoint and 55 passing pytest tests at Pass 6; these are recorded results, not formal verification.

Tier 3 targets the CPython 3.12 frame layout. Do not assume compatibility with other interpreter versions, operating systems, subinterpreters or free-threaded builds without validation. Unsupported or unprofitable code falls back to CPython; cold compilation may outweigh short-lived workload gains.

## Documentation & verification

- [Optimization ledger](benchmarks/empirical/OPTIMIZATION_LEDGER.md) and [empirical measurements](benchmarks/empirical/)
- [Architecture](docs/ARCHITECTURE.md), [compatibility](docs/COMPATIBILITY.md), [limitations](docs/LIMITATIONS.md): consult the ledger for newer implementation changes.

After building the native extensions:

```bash
uv pip install --python .venv/bin/python -e '.[dev]'
.venv/bin/python -m pytest -v
.venv/bin/python -m ziglang test native/core_simd.zig
.venv/bin/python benchmarks/run_benchmarks.py
.venv/bin/python benchmarks/empirical_harness.py
.venv/bin/python benchmarks/startup.py
.venv/bin/python benchmarks/sequence.py
.venv/bin/python benchmarks/regions.py
.venv/bin/python benchmarks/warm_load.py
```

## Development status

Experimental native runtime under active optimization. Passes 0–6 are recorded; subsequent compiler/cache, IR, unboxing, inlining, schema and compatibility improvements remain in progress. Regenerate full-suite results after subsequent checkpoints before making release-wide performance claims.
