# zigaccel — Generalized Transparent Zig Accelerator for CPython

`zigaccel` is a generalized, transparent native acceleration runtime for CPython powered by Zig. Existing Python applications and third-party packages benefit from native Zig execution **without source modifications, decorators, manual type annotations, or replacing the CPython interpreter**.

Built on the architectural research and empirical findings of [`ape-zig-research`](https://github.com/mewmix/ape-zig-research), `zigaccel` generalizes runtime schema specialization, provenance tracking, lazy deferred materialization, and guarded fallback into a three-tier hybrid runtime featuring automatic profile-guided hot-path compilation via CPython's PEP 523 evaluation-frame hook.

## Key Features

- **Three Complementary Execution Tiers**:
  - **Tier 1 (Native Kernel Substitution & Composition)**: Generalized registry with package/version compatibility guards (`packaging`), import-time interception (`sys.meta_path`), zero-copy Python buffer protocol (`Py_buffer`), GIL-free `std.Thread.Pool` batch kernels, and native kernel composition.
  - **Tier 2 (Generalized Runtime Schema Specialization)**: Flat-arena recursive `SchemaNode[]` descriptor engine (`_zigaccel_core.abi3.so`) supporting `int` (with arbitrary-precision fallback), `float`, `bool`, `str` (with O(1) `VerifiedStr` provenance), `bytes`, `None`, `list`, `tuple`, `dict`, `Optional`, `Union`, `TypedDict`, `@dataclass`, Pydantic v2 models, **transparent `jsonschema` acceleration (55.6×)**, generalized **binary protocol layouts (`BinaryLayout` + `LazyRecord`)**, and fused zero-allocation `filter_sum` / `batch_sum_field` aggregations.
  - **Tier 3 (Automatic Hot-Path Compilation)**: CPython 3.12 PEP 523 `_PyInterpreterState_SetEvalFrameFunc` hook with `PyUnstable_Code_GetExtra`, fine-grained `PyDict_Watch` / `PyType_Watch` / closure-cell guards, CPython bytecode → Typed SSA/CFG IR lifter (no source files needed), comprehension-to-scalar fusion (`sum([expr for x in xs if pred])` eliminating intermediate lists), zero-compile-time precompiled kernel matching, header-free Zig 0.14 codegen, content-addressed LRU `.so` disk cache, and Polymorphic Inline Caching (PIC).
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

## Measured Benchmark Results

Measured on Linux x86_64 (2 vCPU), CPython 3.12.16 (with PEP 659 adaptive specialization), Zig 0.14.1 (`benchmarks/run_benchmarks.py`, medians of 5 rounds, 100% output parity verified):

| Workload | Category | Transparent? | Stock CPython 3.12 | `zigaccel` (warm) | Speedup |
| --- | --- | :---: | ---: | ---: | ---: |
| `bytes_fnv1a_51kb` | Bytes loop | Yes | 9.192 ms | 0.079 ms | **116.03×** |
| `clbg_leibniz_pi_200k` | Pure compute | Yes | 27.672 ms | 0.431 ms | **64.20×** |
| `ascii_digit_sum_38kb` | ASCII string loop | Yes | 4.353 ms | 0.074 ms | **58.51×** |
| `pkg_jsonschema_validate_1k` | Unmodified 3rd-party (`jsonschema`) | Yes | 84.371 ms | 1.518 ms | **55.59×** |
| `clbg_spectral_step_250` | CLBG nested array loop | Yes | 17.637 ms | 0.485 ms | **36.33×** |
| `sieve_primes_100k` | Fresh array mutation | Yes | 12.486 ms | 0.595 ms | **20.98×** |
| `pyperf_fib_recursive_30` | Self-recursion | Yes | 194.739 ms | 13.062 ms | **14.91×** |
| `collection_fused_comp_50k` | Fused comprehension (`sum([...])`) | Yes | 2.536 ms | 0.393 ms | **6.45×** |
| `stdlib_colorsys_rgb_to_hsv_50k` | Unmodified stdlib (`colorsys`) | Yes | 73.619 ms | 27.799 ms | **2.65×** |
| `collection_dot_zip_50k` | Precompiled kernel match (`zip`) | Yes | 2.675 ms | 1.137 ms | **2.35×** |
| `pkg_haversine_20k` | Unmodified 3rd-party (`haversine`) | Yes | 26.398 ms | 23.677 ms | **1.11×** |
| `pkg_utm_from_latlon_5k` (w/ NumPy) | Unmodified 3rd-party (`utm`) | Yes | 223.199 ms | 233.777 ms | **0.95×** *(honest regression)* |
| `tier2_pydantic_fused_filter_sum_5k` | Fused schema filter+sum | Tier 2 API | 16.090 ms | 0.329 ms | **48.95×** |
| `tier2_pydantic_batch_dict_5k` | Batch dict validation vs `pydantic_core` | Tier 2 API | 25.592 ms | 4.790 ms | **5.34×** |
| `tier2_binary_fused_sum_5k` | Binary stream fused sum vs `struct` | Tier 2 API | 1.082 ms | 0.207 ms | **5.22×** |
| `tier1_simd_parallel_unhex_5k` | Parallel SIMD unhex vs `binascii` | Tier 1 API | 0.947 ms | 0.494 ms | **1.92×** |
| `tier2_binary_decode_dict_5k` | Binary frame decode vs `struct` | Tier 2 API | 6.028 ms | 4.333 ms | **1.39×** |

- **Geometric Mean Speedup (12 transparent unmodified workloads)**: **12.27×**
- **Geometric Mean Speedup (all 17 workloads)**: **9.51×**
- **Peak Memory on Fused Comprehension (`collection_fused_comp_50k`)**: `807,440 B` (106 allocs) → **`1,069 B`** (13 allocs) (**755× peak Python memory reduction**)
- **Guard Overhead (trivial 1-line scalar function)**: `109.8 ns` → `155.6 ns` (**+45.8 ns/call**)
- **Warm Cache Hit Rate / Load Latency**: **100%** (`17.62 ms` total for 10 functions, ~1.76 ms/function); break-even for `leibniz_pi(200k)` is **5 calls cold / 1 call warm**.
- **Native Coverage & Hit Rate**: **98.69%** of eval calls executed natively (`480,327` native hits, `110` fallbacks, `99.98%` hit rate).

### Empirical Comparison vs Existing Accelerators (`leibniz_pi(200_000)`)

| Runtime / Accelerator | Source Changes Required? | Wall Time | Speedup vs Stock | Compile Latency |
| --- | --- | ---: | ---: | ---: |
| Stock CPython 3.12.16 | None | 26.514 ms | 1.00× | 0 ms |
| NumPy 2.5.5 (vectorized) | Full rewrite to array ops | 4.847 ms | 5.47× | 0 ms |
| **`zigaccel` (Tier 3, transparent)** | **None** | **0.437 ms** | **60.63×** | ~130 ms cold / **1.8 ms warm** |
| Cython 3.3.2 (`cdef` typed `.pyx`) | Manual `.pyx` + C types | 0.306 ms | 86.65× | 2,542 ms |
| Numba 0.68.1 (`@njit`) | `@njit` decorator + LLVM | 0.301 ms | 88.09× | 92.8 ms |

## Documentation & Verification

- [Architecture Deep Dive](docs/ARCHITECTURE.md)
- [Supported Operations & Compatibility Matrix](docs/COMPATIBILITY.md)
- [Documented Limitations & Research Questions](docs/LIMITATIONS.md)
- Run tests: `pytest -v` (28 unit, semantic guard, Hypothesis property, differential fuzzing, third-party, and CLI tests) and `python -m ziglang test native/core_simd.zig`
- Run benchmarks: `python benchmarks/run_benchmarks.py`
