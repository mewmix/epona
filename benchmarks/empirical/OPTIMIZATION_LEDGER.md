# zigaccel Optimization Ledger (`perf/empirical-pass`)

All measurements in this ledger are strictly empirical, reproducible, and verified against CPython 3.12 semantics.
Unavailable hardware counters or environment constraints are documented explicitly rather than fabricated.

## Measurement Environment (Campaign Host)

- **Branch**: `perf/empirical-pass`
- **Starting HEAD**: `1105e047cd340fecf946e3a92371ff99d6b074c9` (descendant of reviewed checkpoint `067b34a229e1ebca3b848a936d85630d24829a71`)
- **OS / Kernel**: `Linux-6.18.65-x86_64-with-glibc2.39` (Ubuntu 24.04 container on KVM)
- **CPU / ISA**: `Intel(R) Xeon(R) CPU @ 2.30GHz`, 2 vCPUs (`affinity=[0, 1]`), L1d 32 KiB, L1i 32 KiB, L2 256 KiB, L3 45 MiB; flags include `sse4_1`, `sse4_2`, `avx`, `avx2`, `fma`, `bmi1`, `bmi2`, `popcnt`
- **Interpreter**: CPython `3.12.16` (built with GCC `13.3.0`)
- **Compilers / Build Flags**:
  - `ziglang==0.14.1` (`-O ReleaseFast -fPIC`; Tier 3 JIT `-mcpu=baseline`)
  - `gcc (Ubuntu 13.3.0-6ubuntu2~24.04.1) 13.3.0` (`-O3 -fPIC -shared`)
  - ASan/UBSan (`gcc -fsanitize=address,undefined`): **available**
  - `objdump`: **available** (`/usr/bin/objdump`)
  - `libc.mallinfo2()` & `resource.getrusage(RUSAGE_SELF).ru_maxrss`: **available**
- **Key Dependency Versions**: `pytest==9.2.0`, `hypothesis==6.170.33`, `pydantic==2.14.4`, `pydantic-core==2.50.5`, `jsonschema==4.26.0`, `haversine==2.9.0`, `utm==0.9.0`, `numpy==2.5.5`, `numba==0.68.1`, `cython==3.3.2`, `packaging==26.4`
- **Unavailable Counters / Constraints**:
  - `perf` (`perf stat` / `perf record`) is not installed in the container; hardware PMU counters (cycles, IPC, branch misses, L1/LLC misses) are unavailable. Static instruction counts and machine code inspection are measured via `objdump -d`.
  - `/usr/bin/time` is not installed; RSS and CPU time are measured via `resource.getrusage(RUSAGE_SELF)` and `time.process_time()`.
  - `pyperformance` is not installed in `.venv` (and isolated PyPI worker bootstrap is unavailable).
  - Host has 2 vCPUs under KVM virtualization (dedicated 4–8 core multicore scaling cannot be demonstrated on this host; concurrency/correctness tests still run with 2–4 threads).

---

## Pass 0 — Baseline Reproduction & Measurement Integrity

- **Baseline Commit**: `1105e047cd340fecf946e3a92371ff99d6b074c9` (measurement updates committed in Pass 0 checkpoint)
- **Hypothesis / Goal**: Reproduce all baseline tests and benchmarks at `1105e04`, eliminate documented measurement flaws (`benchmarks/empirical/README.md`), and establish a trustworthy before-state for every subsystem.
- **Affected Subsystem**: `benchmarks/run_benchmarks.py`, `benchmarks/sequence.py`, `benchmarks/empirical_harness.py`, `benchmarks/empirical/OPTIMIZATION_LEDGER.md`
- **Changes Made**:
  1. Fixed inequivalent Pydantic comparisons in `benchmarks/run_benchmarks.py`: replaced `model_validate().model_dump()` vs dict-only validation with apples-to-apples `tier2_pydantic_batch_model_equiv_5k` (`TypeAdapter(list[EventModel])` vs `construct_objects=True`) and `tier2_pydantic_batch_dict_equiv_5k` (`TypeAdapter(list[EventDictTD])` vs `construct_objects=False`).
  2. Asserted `native_hits > 0` on every workload expected to be natively accelerated; separated `collection_fused_comp_int_50k` (genuinely fused & native) from `rejected_float_builtin_sum_comp_50k` (intentionally rejected float builtin `sum`, tracked honestly with `hits=0`).
  3. Added accurate Python + native memory telemetry (`tracemalloc` peak & positive live-block delta labeled accurately + `mallinfo2()` native heap delta + `ru_maxrss`), time-weighted native coverage (`measure_native_time=True` instrumentation pass), dispersion (`min`/`median`/`IQR`/`p95`), and randomized measurement order.
  4. Expanded `benchmarks/sequence.py` to measure `early_exit_first`, `early_exit_middle`, `early_exit_last`, `early_exit_absent`, and `dense_full_scan_sum` against stock CPython with native-hit assertions.
  5. Added `benchmarks/empirical_harness.py` measuring unsupported-frame overhead (`stock` vs `installed_disabled` vs `installed_active`), cold `CodeExtra` native heap footprint (`mallinfo2` over 500 cold functions), `za_eval_frame` static instruction count (`objdump`), and full compilation lifecycle separation (cold toolchain, warm toolchain/cold spec, warm attach in NEW compiler-free subprocess).
- **Correctness Verification**:
  - `.venv/bin/python -m pytest -v`: **37 passed** (0 failed)
  - `.venv/bin/python -m ziglang test native/core_simd.zig`: **1/1 passed**

### Pass 0 Raw Baseline Measurements

#### 1. Startup (`benchmarks/startup.py`, 9 randomized fresh processes/mode)
| Mode | Median Total (ms) | Peak RSS (KiB) |
| --- | ---: | ---: |
| `off` (`enable_tier1=2=3=False`) | 44.334 | 11,136 |
| `1` (Tier 1 only) | 59.043 | 11,904 |
| `2` (Tier 2 only) | 60.033 | 11,904 |
| `3` (Tier 3 only) | 57.981 | 11,904 |
| `123` (All tiers) | 65.759 | 12,032 |

#### 2. Hook Overhead, Cold Metadata Footprint & Compilation Lifecycle (`benchmarks/empirical_harness.py`)
| Metric | Baseline Value |
| --- | ---: |
| `za_eval_frame` static x86-64 instructions (`objdump -d`) | **890 insns** |
| Cold metadata native heap (`500` cold code objects, `mallinfo2`) | **288,000 B (576.0 B / cold code object)** |
| Unsupported `dict_op` (stock / installed-disabled / installed-active) | `222.50 ns` / `286.12 ns` (+63.62 ns) / `313.02 ns` (**+90.52 ns, 1.407×**) |
| Unsupported `str_fmt` (stock / installed-disabled / installed-active) | `314.23 ns` / `377.14 ns` (+62.91 ns) / `411.03 ns` (**+96.80 ns, 1.308×**) |
| Trivial monomorphic native dispatch (`noop_scalar`, stock -> zigaccel) | `107.1 ns` -> `169.0 ns` (**+61.9 ns/call**) |
| Cold toolchain + cold specialization (`tri`) | **6,596.68 ms** |
| Warm toolchain + cold specialization (`tri`, median of 3) | **212.75 ms** (IQR 1.58 ms) |
| Warm artifact attach in NEW compiler-free process (`tri`, median of 7) | **2.431 ms** (IQR 0.206 ms) |
| In-process warm attach (`benchmarks/warm_load.py`, median of 11) | **0.307 ms** (306.5 µs) |
| Inlined helper loop (`benchmarks/regions.py`, `n=100k`) | stock `20.52 ms` -> active `0.212 ms` (**96.70×**), cold `6,851.7 ms` |

#### 3. Sequence Traversal & Early-Exit vs Stock CPython (`benchmarks/sequence.py`, `N=100,000`)
| Scenario | Stock Median | Active Median | Speedup | Native Hits |
| --- | ---: | ---: | ---: | ---: |
| `early_exit_first` (idx 0) | 128.94 ns | 112.70 ns | **1.14×** | 2,201 |
| `early_exit_middle` (idx 50k) | 966.84 µs | 276.45 µs | **3.50×** | 111 |
| `early_exit_last` (idx 99,999) | 1,980.81 µs | 568.86 µs | **3.48×** | 111 |
| `early_exit_absent` (full scan) | 1,954.65 µs | 558.82 µs | **3.50×** | 111 |
| `dense_full_scan_sum` (`sum_loop_i64`) | 4,624.99 µs | 732.29 µs | **6.32×** | 111 |

#### 4. Full Suite (`benchmarks/run_benchmarks.py`, medians of 7 rounds, randomized order)
| Workload | Stock (ms) | Zigaccel (ms) | Speedup | Native Hits / FB |
| --- | ---: | ---: | ---: | ---: |
| `bytes_fnv1a_51kb` | 10.891 | 0.079 | **137.54×** | 7 / 0 |
| `clbg_leibniz_pi_200k` | 27.458 | 0.430 | **63.86×** | 7 / 0 |
| `ascii_digit_sum_38kb` | 4.711 | 0.077 | **61.50×** | 7 / 0 |
| `clbg_spectral_step_250` | 19.314 | 0.509 | **37.95×** | 7 / 0 |
| `pkg_jsonschema_validate_1k` | 87.766 | 2.463 | **35.64×** | 7,000 / 0 |
| `sieve_primes_100k` | 13.102 | 0.574 | **22.82×** | 7 / 0 |
| `pyperf_fib_recursive_30` | 208.891 | 14.623 | **14.29×** | 7 / 0 |
| `collection_fused_comp_int_50k` | 2.106 | 0.457 | **4.61×** | 7 / 0 |
| `collection_dot_zip_50k` | 2.885 | 0.739 | **3.90×** | 7 / 0 |
| `stdlib_colorsys_rgb_to_hsv_50k` | 75.107 | 27.065 | **2.78×** | 350,000 / 0 |
| `pkg_haversine_20k` | 27.261 | 25.274 | **1.08×** | 279,986 / 0 |
| `pkg_utm_from_latlon_5k` | 237.163 | 253.988 | **0.93×** | 35,000 / 0 |
| `rejected_float_builtin_sum_comp_50k` | 3.016 | 2.690 | 1.12× *(rejected)* | 0 / 0 |
| `tier2_binary_fused_sum_5k` | 1.101 | 0.216 | **5.10×** | — |
| `tier2_binary_decode_dict_5k` | 6.538 | 4.536 | **1.44×** | — |
| `tier1_simd_parallel_unhex_5k` | 1.030 | 0.788 | **1.31×** | — |
| `tier2_record_filter_sum_5k` | 0.487 | 0.402 | **1.21×** | — |
| `tier2_pydantic_batch_dict_equiv_5k` | 5.423 | 4.870 | **1.11×** | — |
| `tier2_pydantic_batch_model_equiv_5k` | 18.042 | 18.902 | **0.95×** | — |

- **Geometric Mean Speedup (12 transparent unmodified workloads)**: **12.30×**
- **Geometric Mean Speedup (all 19 workloads)**: **5.60×**
- **Instrumented Native Coverage**: call-count `99.99%`, **time-weighted `57.53%`**
- **Memory (`fused_comprehension_int` 50k)**: stock `py_traced_peak = 219,680 B` -> accel `1,101 B` (**199.5× reduction**)
- **Status**: **Accepted** (baseline measurement integrity established).
- **Next Action**: Pass 1 — P0 semantic and memory safety fixes (Section 2.1–2.5), reproducing every defect with failing native-executed tests before fixing.

---

## Pass 1.1 — P0 2.1: Exact Mixed `int`/`float` Comparisons & Mixed `min`/`max`

- **Parent Commit**: `e2b302722735961001f5a3043cadb0125c812e87`
- **Hypothesis / Defect**: `COMPARE_OP` in `tier3/lifter.py` promoted mixed `I64`/`F64` comparisons via `cast_i64_to_f64`, causing precision loss above `2**53` (reproduced natively: `eq_if(9007199254740993, 9007199254740992.0)` returned `True` with `hits=1`; mixed `min(9007199254740992, 9007199254740992.0)` returned `float` instead of `int`). Also fixed a Zig codegen bug on `bool` tuple returns (`orelse` on non-optional `*PyObject`).
- **Affected Subsystem**: `src/zigaccel/tier3/lifter.py`, `src/zigaccel/tier3/codegen.py`, `src/zigaccel/tier3/optimizer.py`, `src/zigaccel/tier3/compiler.py`, `tests/test_p0_safety.py`
- **Fix**:
  - Added exact `i64_f64_*` and `f64_i64_*` IR comparison ops lowered to exact `pyCmpI64F64(a: i64, b: f64) ?std.math.Order` in Zig (handles `NaN`, `±inf`, `-0.0`, `±2**53 ± 1`, `i64` extremes without lossy `f64` conversion or deopt).
  - Restricted builtin `min`/`max` lifting to homogeneous numeric types so concrete winner type and exact mixed comparison semantics stay in CPython.
  - Fixed `bool` tuple return materialization in `codegen.py` and bumped manifest tag to `manifest-2`.
- **Correctness Verification**:
  - `tests/test_p0_safety.py`: tested all 6 operators × both operand orders × 288 boundary pairs (`2**53 ± 1`, `i64` min/max, `NaN`, `±inf`, `±0.0`, fractions) with verified native hits (`>= 288` hits per function) + mixed `min`/`max` concrete type parity.
  - Full suite: **39 passed** (0 failed).
- **Status**: **Accepted** (P0 semantic correctness fix).
- **Next Action**: Pass 1.2 — P0 2.2 (borrowed pointers across GIL release & buffer contract) and P0 2.3 (descriptor bounds/overflow/cycle validation).

---

## Pass 1.2 — P0 2.2 & 2.3: GIL/Buffer Ownership Safety & Descriptor Bounds/Cycle Validation

- **Parent Commit**: `ff32cab75fc8078ade28fa77411f7869f4e146c1`
- **Hypotheses / Defects Reproduced**:
  - **2.2a (`za_try_buffer_dot_f64`)**: `PyBUF_SIMPLE` accepted `array('q')` (int64), `array('f')` (float32), raw `bytes`, strided slices, 2D arrays, and big-endian floats (reproduced: returned `0.0` on `array('q', [1,2,3,4])`), and released GIL over mutable buffer backing storage.
  - **2.2b (`za_try_parallel_unhex_batch`, `za_try_xor_bytes`, `za_try_byte_freq`)**: `za_try_parallel_unhex_batch` borrowed `PyUnicodeObject` UTF-8 pointers from a mutable input `list` without retaining strong references across `PyEval_SaveThread()`; `za_try_xor_bytes`/`za_try_byte_freq` released GIL on mutable `bytearray`/buffer views.
  - **2.3 (`py_compile_schema`, `py_compile_binary_schema`, `scanBinOffsets`)**: Accepted empty/OOB `root_idx`, OOB/`u32`-overflowing child & field slices, OOB `children[]` / `fields[].node_idx`, `u32`/`u16` narrowing truncations, invalid flags, cyclic graphs, and >32 depth descriptors before unchecked `ReleaseFast` Zig traversal.
- **Affected Subsystem**: `native/module_core.c`, `native/kernels.zig`, `native/schema_engine.zig`, `tests/test_p0_safety.py`
- **Fixes**:
  - Added strict `za_get_f64_contiguous_buffer` (`PyBUF_FORMAT | PyBUF_STRIDES | PyBUF_C_CONTIGUOUS`, `ndim==1`, `itemsize==8`, native double format, contiguous stride) and kept GIL held in `za_try_buffer_dot_f64`.
  - Retained strong references (`owners[]`) to every exact `str` owner in `za_try_parallel_unhex_batch` until after `pool.waitAndWork` and `PyEval_RestoreThread`.
  - Gated GIL release in `za_try_xor_bytes` and `za_try_byte_freq` strictly on provably immutable exact `bytes` (`za_is_bytes_exact`).
  - Added full bounds, overflow, flag, exact-`str`, narrowing, O(V+E) DAG cycle, and `MAX_SCHEMA_DEPTH` validation to `py_compile_schema` and `py_compile_binary_schema`, plus overflow-safe remaining-length checks and `u32` range guard in `scanBinOffsets`.
- **Correctness Verification**:
  - Reproducing tests in `tests/test_p0_safety.py` (buffer contract, concurrent `list.clear()` stress subprocess, 18 malformed schema + 3 binary descriptor fuzz cases): **5/5 passed**.
  - **ASan + UBSan + Zig `ReleaseSafe`** (`gcc -fsanitize=address,undefined` + `zig build-obj -O ReleaseSafe`): **`ASAN_UBSAN_RELEASESAFE_OK`** (zero sanitizer or safety-check errors under concurrent clear stress and malformed descriptors).
  - `zig test native/core_simd.zig`: **1/1 passed**; full `pytest`: **42 passed**.
- **Status**: **Accepted** (P0 memory safety fix).
- **Next Action**: Pass 1.3 — P0 2.4 (cache & dependency soundness + `PyDict_EVENT_CLONE`) and P0 2.5 (frame lifecycle, direct API limits, `NULL` locals, reentrant destructors, third-party PEP 523 hooks, subinterpreter/free-threaded guards, runtime generations).

---

## Pass 1.3 — P0 2.4 & 2.5: Cache/Dependency Soundness & PEP 523 Frame Lifecycle Hardening

- **Parent Commit**: `090b52b3c91b7bd412a70fb03066819de7664031`
- **Hypotheses / Defects Reproduced**:
  - **2.4a (stale compile attach when `manifest_path is None`)**: Reproduced silently returning `90` instead of `405` when a scalar global (`MULT`) mutated during `compile_source()` with `enable_disk_cache=False` (where `manifest_path` returned `None` and post-compile revalidation was skipped).
  - **2.4b (`PyDict_EVENT_CLONE` ignored & manifest schema/negative-cache hardening)**: `dict_watch_callback` ignored `PyDict_EVENT_CLONED`; `save_rejection` cached transient/environmental rejections; `read_manifest` did not verify schema version, ABI, target, config, or field types.
  - **2.5a (direct attach >8 args OOB)**: Reproduced `hook.attach_callable(ten_args.__code__, ...)` succeeding without raising `ValueError`, setting `ent->nargs = 10` over an 8-element `guard_types[8]` array.
  - **2.5b (frame lifecycle, `NULL` locals, reentrant destructors, third-party PEP 523 hooks, subinterpreters, runtime generations)**: `clear_and_pop_frame` decref'd `localsplus[]` before popping `tstate->datastack_top`; `za_eval_frame` lacked `locals[a] == NULL` checks, in-flight snapshot of `PicEntry` fields, runtime generation resets, subinterpreter rejection, and third-party eval-hook collision checks.
- **Affected Subsystem**: `src/zigaccel/tier3/ir.py`, `src/zigaccel/tier3/lifter.py`, `src/zigaccel/tier3/pipeline.py`, `src/zigaccel/tier3/compiler.py`, `native/eval_hook.c`, `tests/test_p0_safety.py`
- **Fixes**:
  - Captured complete `lift_assumptions` (`dict_val`, `dict_absent`, `cell`, `fn_code`, `fn_globals`) during lifting and revalidated unconditionally under the GIL right before attach even when `manifest_path` is `None`.
  - Added `stable` flag to `LiftError` so only stable structural/opcode rejections are negative-cached; refused manifest persistence when `ir.dependencies` is non-empty; added strict `schema_version=2`, ABI, target, config, and type checks in `read_manifest` (preserving compiler-free warm hits).
  - Handled `PyDict_EVENT_CLONED` in `dict_watch_callback`.
  - Rewrote `clear_and_pop_frame` to extract owned refs and pop `tstate->datastack_top` BEFORE any `Py_DECREF` runs (safe against reentrant `__del__` destructors).
  - Added `validate_attach_target` (<=8 args, no kwonly/varargs/generators, `arg_types` length/type checks), `NULL` locals checks, in-flight `PicEntry` snapshotting, `g_runtime_generation` reset across `install`/`uninstall`, main-interpreter-only guard, `#ifdef Py_GIL_DISABLED` guard, and non-clobbering third-party PEP 523 hook check.
- **Correctness Verification**:
  - `tests/test_p0_safety.py`: **9/9 passed** (including compile-race revalidation, `dict.update`/clone invalidation, corrupt manifest recovery, >8-arg attach rejection, runtime generation reset, reentrant `__del__` on frame pop, and PEP 669 `sys.monitoring`).
  - Full `pytest`: **46/46 passed** (0 failed).
- **Status**: **Accepted** (all P0 2.1–2.5 safety defects resolved and verified).
- **Next Action**: Pass 2 — PEP 523 cold metadata split (`CodeMeta` 24 B + zero-alloc ineligible sentinel + lazy `SpecState`), in-place `<opcode.h>` loop scan, monomorphic fast-path dispatch & cold-path outlining (`__attribute__((noinline, cold))`), and configurable telemetry levels (`AGENTS.md` Section 3).

---

## Pass 2 — PEP 523 Cold Metadata Split, In-Place Loop Scan & Monomorphic Fast Path

- **Parent Commit**: `a9908ac72f7c240141126b95529b87bf6f5ceb52`
- **Hypothesis**: Splitting `CodeExtra` (~568 B allocated eagerly for every observed Python code object) into a 24-byte `CodeMeta` + zero-allocation static `g_ineligible_sentinel` + lazily allocated 256-byte `SpecState` (inlining 1 `PicEntry`, allocating `poly[]` only when `pic_count > 1`), eliminating per-frame `__tls_get_addr@plt` via `g_active_callbacks == 0`, replacing hardcoded-opcode bytes allocation with cached in-place `_PyCode_CODE(code)` scanning, outlining cold paths, and supporting configurable telemetry levels (`0=off`, `1=counters`, `2=sampled 1/64`, `3=detailed`) will dramatically shrink cold memory footprint, reduce `za_eval_frame` instruction count by >30%, and cut active dispatch & unsupported-frame overhead.
- **Affected Subsystem**: `native/eval_hook.c`, `src/zigaccel/config.py`, `src/zigaccel/tier3/pipeline.py`, `tests/test_eval_hook.py`
- **Raw Before / After Measurements**:
  | Metric | Baseline (Pass 0) | Pass 2 | Delta |
  | --- | ---: | ---: | ---: |
  | `za_eval_frame` static x86-64 insns (`objdump -d`) | 890 insns | **114 insns** | **-87.2%** |
  | Cold metadata native heap (`500` cold codes, `mallinfo2`) | 288,000 B (576.0 B/code) | **16,736 B (33.5 B/code)** | **-94.2% (17.2× smaller)** |
  | Struct sizes (`hook.meta_sizes()`) | ~568 B eager | `CodeMeta` **24 B**, `SpecState` **256 B**, `PicEntry` **104 B** | Zero-alloc ineligible sentinel (`0 B`) |
  | Unsupported `dict_op` active overhead vs stock | +90.52 ns (1.407×) | **+78.12 ns (1.346×)** | Active-over-disabled: +26.9 ns -> **+7.9–11.6 ns** |
  | Unsupported `str_fmt` active overhead vs stock | +96.80 ns (1.308×) | **+74.60 ns (1.235×)** | Active-over-disabled: +33.9 ns -> **+5.2 ns (min)** |
  | Trivial monomorphic `noop_scalar` (`telemetry=1` vs stock) | +61.9 ns/call | **+46.6 ns/call** (`210.3 ns` vs `163.7 ns`) | **-24.7% dispatch overhead** |
  | Telemetry timing overhead (`noop_scalar`, `lvl 0/1/2/3`) | — | `218.0 / 210.3 / 245.2 / 280.2 ns` | Sampled (`lvl=2`) cuts timing cost ~50% vs `lvl=3` |
- **Note on Remaining Unsupported Overhead**: CPython 3.12 disables inlined Python-to-Python frame calls whenever a PEP 523 eval hook is installed (`installed_disabled` alone adds ~66 ns on `dict_op` and ~63–92 ns on `str_fmt`). Our active hook adds only ~5–12 ns on top of CPython's PEP 523 frame transition.
- **Correctness Verification**:
  - Added `test_compact_cold_metadata_and_telemetry_levels` in `tests/test_eval_hook.py`.
  - Full `.venv/bin/python -m pytest -q`: **47/47 passed** (0 failed).
- **Regressions**: None observed.
- **Status**: **Accepted**.
- **Next Action**: Pass 3 — Representation-aware PIC (`elem_kinds[8]` O(1) element-kind guard in `PicEntry`), structured `ZaGuardStatus` return codes, per-signature bounded rejection table (never blacklisting entire code object on single-signature failure), and zero-slice `observe_value_type` (`AGENTS.md` Section 4).

---

## Pass 3 — Representation-Aware PIC, Structured Rejection Taxonomy & Zero-Slice Observation

- **Parent Commit**: `dae324c7f7c4bbacab53ef2baa9e75ee4d817a2c`
- **Hypothesis**: Adding an O(1) container element-representation guard (`elem_kinds[8]` peeking index 0 on non-empty exact `list`/`tuple`) in `PicEntry`, distinguishing `ZaGuardStatus` outcomes (`OK`, `TYPE_MISMATCH`, `REPR_MISMATCH`, `VALUE_DEOPT`, `DEP_INVALID`, `FRAME_INELIGIBLE`, `EXCEPTION`), promoting hot polymorphic entries into the inline `mono` slot with LFU eviction, separating permanent code-level rejections (`check_code_static_eligibility`) from per-signature rejections (`hook.reject_signature` with 8-slot C hash cache), and eliminating slice allocations in `observe_value_type` will allow `list[i64]`/`list[f64]` and `tuple[i64]`/`tuple[f64]` to coexist at full native speed without blacklisting functions on transient/unsupported signatures.
- **Affected Subsystem**: `native/eval_hook.c`, `src/zigaccel/tier3/types.py`, `src/zigaccel/tier3/lifter.py`, `src/zigaccel/tier3/pipeline.py`, `tests/test_eval_hook.py`
- **Raw Before / After Measurements**:
  | Metric | Before (Pass 2) | Pass 3 | Delta |
  | --- | ---: | ---: | ---: |
  | Alternating `list[int]`/`list[float]` (`sum_seq`, 500 pairs × 2k) | `pic_count=1`, 500 `guard_fails` (float suppressed) | **`pic_count=2`, `1,000` hits, `0` guard fails**, `78.76 ms -> 16.90 ms` (**4.66×**) | Full native specialization of both representations |
  | Unsupported initial signature (`[]`, `[1,"a"]`, `10**30`) then `int` | Permanently blacklisted (`0` hits) | **Specializes `int` & `float` (`pic_count=2`, `pic_promotions>=1`)** | Zero cross-signature poisoning |
  | `observe_value_type` on 10k-element list/tuple (400 calls) | Allocates `val[:16]` slice per call | **Zero slice allocations** (`tracemalloc` peak < 4 KiB) | Eliminated allocation churn |
  | `za_eval_frame` static insns / `CodeMeta` size | 114 insns / 24 B | **114 insns / 24 B** (`SpecState` 336 B, `PicEntry` 120 B) | Zero regression on cold/unsupported gate |
- **Correctness Verification**:
  - Added 3 new tests in `tests/test_eval_hook.py`: `test_representation_aware_pic_alternating_list_and_tuple`, `test_signature_rejection_never_poisons_code_and_pic_promotion`, `test_observe_value_type_zero_slice_allocation`.
  - Full `.venv/bin/python -m pytest -q`: **50/50 passed** (0 failed).
- **Regressions**: None (`za_eval_frame` unchanged at 114 insns; `CodeMeta` unchanged at 24 B).
- **Status**: **Accepted**.
- **Next Action**: Pass 4 — Precise per-namespace dependency invalidation (`AGENTS.md` Section 5): replace coarse global `g_globals_version`/`g_watched_global_keys` with per-dict `(dict_ptr, epoch, watched_keys)` tracking cleaned up safely on `PyDict_EVENT_DEALLOCATED` so mutating module A's global causes 0 invalidations in module B.

---

## Pass 4 — Precise Per-Namespace `DictEpoch` Invalidation & Compiled `DepCheck` Vectors

- **Parent Commit**: `0b9032a0e4eea9c3d83d4e96b7df83e311c713d5`
- **Hypothesis**: Replacing the single global `g_globals_version`/`g_watched_global_keys` set and per-dispatch Python tuple/`PyDict_GetItem` traversal with refcounted per-dict `DictEpoch` entries in an open-addressed pointer hash table (`g_dict_table`, cleaned up on `PyDict_EVENT_DEALLOCATED` with zero arbitrary Python execution) and compiled C `DepCheck` arrays (`DEP_DICT_EPOCH`, `DEP_FUNC_CODE`, `DEP_CELL_VAL`) will eliminate cross-module collateral invalidations, support independent custom `__builtins__` dicts, eliminate ABA/dangling-pointer UB, and remove per-dispatch dict lookups.
- **Affected Subsystem**: `native/eval_hook.c`, `tests/test_eval_hook.py`
- **Raw Before / After Measurements**:
  | Metric | Before (Pass 3) | Pass 4 | Delta |
  | --- | ---: | ---: | ---: |
  | Cross-module identical key (`FACTOR` mutated 5× in `ns_a`) | 5 collateral invalidations in `ns_b` | **0 guard fails / 0 invalidations in `ns_b`** | **100% collateral invalidations eliminated** |
  | Custom `__builtins__` mutation (`custom_b["len"]`) | Single global `g_watched_builtins_dict` (broken for multiple dicts) | **Isolated per-dict `builtins_epoch`** (0 guard fails on std builtins) | Full multi-builtins isolation |
  | Ephemeral dict cleanup (`PyDict_EVENT_DEALLOCATED`) | Leaked key names in global set; pointer hazard | **`watched_dicts_count` returns to baseline**, `dict_ptr=NULL` + `epoch++` | Zero leak, zero ABA/UAF |
  | Inlined dependency dispatch (`caller` -> 2× `leaf`, 200k calls) | Per-dispatch tuple walk + `PyDict_GetItem` | **Compiled `DepCheck` epoch/code ptr compare**: `310.3 ns -> 293.1 ns` (`1.06×`) | Zero dict hashing on dispatch |
  | Memory footprint (`hook.meta_sizes()`) | `CodeMeta` 24 B | **`CodeMeta` 24 B**, `SpecState` 360 B, `PicEntry` 128 B, `DictEpoch` 280 B/watched dict | Bounded per-namespace cost |
- **Correctness Verification**:
  - Added `test_per_namespace_dict_epoch_zero_collateral_invalidation` and `test_custom_builtins_and_dict_dealloc_cleanup` in `tests/test_eval_hook.py`.
  - Full `.venv/bin/python -m pytest -q`: **52/52 passed** (0 failed).
- **Regressions**: None.
- **Status**: **Accepted**.
- **Next Action**: Pass 5 — Profitability model & cold startup trim (`AGENTS.md` Section 6 & startup target): eliminate `dataclasses`/`pathlib` cold import overhead in `config.py`/`telemetry.py` and add cost-utility admission gating (distinct thresholds for precompiled kernels, warm manifests, and cold JIT; skip unprofitable tiny loop-free helpers and cap per-process compile budget) to fix `pkg_utm_from_latlon_5k` (`0.93×`) and short-lived script regressions.

---

## Pass 5 — Cold Startup Elimination, Tier 2 Isolation & Cost-Utility Profitability Model

- **Parent Commit**: `b8b9e91b72a24919ea8784869e74fe9b7234c92b`
- **Hypothesis**:
  1. `python -X importtime` revealed `dataclasses` (~33.9 ms -> `inspect`/`ast`/`dis`/`tokenize`), `typing` (~16.7 ms -> `re`), and `pathlib` (~11.1 ms -> `urllib.parse`/`ipaddress`) accounted for >85% of cold startup latency across all modes, and `enable_tier2=True` unnecessarily imported `tier1.registry` + `builtin_kernels`. Removing eager `dataclasses`/`typing`/`pathlib` imports on the startup path and isolating Tier 2's lazy `jsonschema` meta_path hook will cut startup time >75% and reduce RSS across all modes.
  2. Adding an empirically calibrated cost-utility profitability model (`tier3/profitability.py`) and enforcing `max_compiled_per_process` and `max_compile_time_ms` budgets will eliminate pathological cold-compile waste on short-lived no-benefit scripts while admitting precompiled kernels, loops, recursion, and math-heavy regions.
- **Affected Subsystem**: `src/zigaccel/__init__.py`, `src/zigaccel/config.py`, `src/zigaccel/telemetry.py`, `src/zigaccel/native_loader.py`, `src/zigaccel/tier1/registry.py`, `src/zigaccel/tier1/builtin_kernels.py`, `src/zigaccel/tier3/__init__.py`, `src/zigaccel/tier3/profitability.py`, `src/zigaccel/tier3/pipeline.py`, `tests/test_eval_hook.py`
- **Raw Before / After Measurements**:
  - **Cold Startup (`benchmarks/startup.py`, 9 randomized fresh processes/mode)**:
    | Mode | Baseline (ms) | Pass 5 (ms) | Reduction / Speedup | Peak RSS (KiB) |
    | --- | ---: | ---: | ---: | ---: |
    | `off` (`enable_tier1=2=3=False`) | 44.334 | **7.702** | **-82.6% (5.76× faster)** | 11,136 -> **10,368 (-768 KiB)** |
    | `1` (Tier 1 only) | 59.043 | **10.798** | **-81.7% (5.47× faster)** | 11,904 -> **10,368 (-1,536 KiB)** |
    | `2` (Tier 2 only) | 60.033 | **7.579** | **-87.4% (7.92× faster)** | 11,904 -> **10,368 (-1,536 KiB)** |
    | `3` (Tier 3 only) | 57.981 | **10.105** | **-82.6% (5.74× faster)** | 11,904 -> **10,368 (-1,536 KiB)** |
    | `123` (All tiers) | 65.759 | **11.235** | **-82.9% (5.85× faster)** | 12,032 -> **10,368 (-1,664 KiB)** |
  - **Short-Lived No-Benefit Workload (`15` tiny loop-free helpers × `30` calls, fresh cache)**:
    | Config | Wall Time (ms) | Compiled / Rejected | Speedup vs Un-gated |
    | --- | ---: | ---: | ---: |
    | Stock CPython | 0.072 | — | — |
    | `enable_profitability_model=False` | 9,258.3 | 15 compiled / 0 rejected | 1.0× |
    | `enable_profitability_model=True` | **6.45** | **0 compiled / 15 `[unprofitable]`** | **1,435.2× faster** |
- **Correctness Verification**:
  - Added `test_profitability_model_skips_tiny_helpers_and_enforces_budget` and `test_tier2_isolation_does_not_import_tier1` in `tests/test_eval_hook.py`.
  - Full `.venv/bin/python -m pytest -q`: **54/54 passed** (0 failed).
- **Regressions**: None.
- **Status**: **Accepted**.
- **Next Action**: Pass 6 — Structural precompiled kernel registry (`AGENTS.md` Section 8): expand `_zigaccel_core` + `tier3/kernel_matcher.py` with exact verified IR structural matchers for reusable zero-compile kernel families (`sum_loop_i64`, `min`/`max` over `list[i64]`/`list[f64]`, `dot(list[i64], list[i64])`, `dot(list[f64], list[f64])`, `count_byte`/byte histogram, `bytes_fnv1a`/byte reductions, predicate count & early-exit linear scan) and benchmark zero-compile coverage.








## Pass 6 — Structural precompiled kernel registry & direct C-ABI capsule dispatch (AGENTS.md §8)

- Parent: `e08660c971b9cc3c132ec0e3e252a0bfabeec178`
- Hypothesis: common hot-loop shapes can be matched structurally (complete CFG) and dispatched to precompiled abi3 Zig kernels with zero JIT compile latency.
- Files: `native/kernels.zig`, `native/module_core.c`, `native/eval_hook.c`, `src/zigaccel/tier3/kernel_matcher.py`, `src/zigaccel/tier3/pipeline.py`, `tests/test_tier3_compiler.py`.
- Kernel families (6): `sum(xs)`, sum loop i64/f64, `zip` dot i64/f64, filtered affine sum / predicate count, early-exit `enumerate` search, SIMD `count_byte`. Direct `ZigNativeFn` capsules via `core.get_direct_kernel` + `hook.attach_native_capsule`.
- Measurements (CPython 3.12.16, 2 vCPU):
  - `count_byte` 51.2 KB, `enable_zig_jit=False`: 1.068 ms -> 0.0014 ms (771.7×), `zig_compiled=0`.
  - `dispatch_4elem` callable vs capsule: 323.6 ns -> 323.5 ns (parity for 1-arg; capsule avoids arg parsing for multi-arg kernels).
  - `benchmarks/sequence.py` N=100k, zero compile: early_exit_first 129.54 ns -> 120.22 ns (1.08×); middle 999.34 µs -> 280.58 µs (3.56×); last 1,962.91 µs -> 610.92 µs (3.21×); absent 2,018.70 µs -> 561.17 µs (3.60×); dense_full_scan_sum 4,807.86 µs -> 1,148.99 µs (4.18×).
  - Honest tradeoff: JIT path for dense_full_scan_sum reaches 732 µs (6.32×) but costs ~210 ms compile; abi3 kernel pays `PyList_GetItem`/`PyLong_AsLongLongAndOverflow` per element. Candidate for Pass 9 fast unboxing.
- Verification: `pytest -q` 55/55 passed; native build zero warnings.

---

## Release Engineering & Portability Campaign (Phases 0–3)

### Phase 0 — Release Infrastructure, Interleaved Regression Gating & `main` Release Verification

- **Merged Checkpoint**: `0032207` on `main` (PR #3); verified published GitHub Release `v0.1.0.dev8` (run `48144583646`).
- **Root Causes Addressed**:
  1. Hosted `macos-15` ARM64 runner cancellation: traced to GitHub Actions macOS ARM64 queue/concurrency scheduling; validated clean rerun producing all 4 initial wheels (`manylinux_2_28` x86_64/aarch64, `macosx` x86_64/arm64) with PEP 440 metadata and generated `uv run` install commands.
  2. Inconsistent `tier1_simd_parallel_unhex_5k` regression gate noise: cold `std.Thread.Pool` warmup and single-pair hosted-runner variance caused false positives. Added Tier 1/2 pool warmup and 3-pair interleaved baseline/candidate measurements in `benchmarks/regression_gate.py` + `.github/workflows/wheels.yml` while preserving strict regression detection and mandatory native-hit assertions.
- **Verification**: Automatic CI remains `main`-only (`push: branches: [main]` + `workflow_dispatch`); compiler-free wheel installation verified via `tests/wheel_smoke.py`.

### Phase 1 — CPython 3.11–3.15 Portability (Stable ABI Core, Frame Adapter & Bytecode Frontend)

- **Checkpoint**: `b2d94f2496a131f459f1357b8815b5e3eb4c322c` on `feat/portability`.
- **Affected Subsystems**:
  - **Stable ABI Core (`native/module_core.c`, `native/kernels.zig`)**: Audited `_epona_core.abi3.so` with `abi3audit` against `Py_LIMITED_API 0x030B0000` — **0 ABI violations**. Routed `PyExc_ValueError`, `PyExc_TypeError`, and `PyExc_MemoryError` through C shims (`za_set_*_error`) so Zig never references Windows `dllimport` data symbols directly.
  - **Narrow Frame Adapter (`native/py_frame_adapter.h`, `native/eval_hook.c`)**: Isolated CPython 3.11–3.15 internals (`f_code`/`f_executable`/`_PyStackRef`, `stacktop`/`stackpointer`, frame ownership & reentrant-destructor-safe teardown, `PyDict_Watch` on 3.12+ vs `ma_version_tag` on 3.11, `sys.monitoring` on 3.12+ vs `sys.settrace` on 3.11, code-extra APIs, `Py_BUILD_CORE_MODULE` for Windows `dllimport`, and `epona_c_stack_has_headroom` + `g_fallback_marker` stack-frame unwinding). Explicitly rejects free-threaded (`Py_GIL_DISABLED`) builds. Zero hot-path regression on 3.12 (`za_eval_frame` remains 113–115 instructions).
  - **Version-Aware Bytecode Frontend (`src/epona/tier3/bytecode_frontend.py`, `lifter.py`, `optimizer.py`, `kernel_matcher.py`, `compiler.py`)**: Derives opcode, inline-cache, and stack-effect metadata from target CPython's `dis` module (`BYTECODE_FRONTEND_FINGERPRINT`); normalizes 3.11–3.15 bytecode idioms (`LOAD_COMMON_CONSTANT` on 3.15, `LOAD_SMALL_INT`, `LOAD_FAST_BORROW*`, `TO_BOOL`, `POP_ITER`, 2-slot 3.15 `GET_ITER`, 3.11 `LOAD_METHOD` / `FOR_ITER` exit pop, 3.13+ `[callable, NULL]` order); adds `simplify_empty_jumps(ir)` for 3.11 trampolines; enforces strict cross-version cache isolation in `manifest-3`.
- **Correctness, Sanitizer & Compiler-Free Verification (Linux x86_64)**:
  - Full `pytest -v`: **76/76 passed** on CPython 3.11.18, 3.12.16, 3.13.18, 3.14.10, and 3.15.2 (`ziglang==0.14.1`).
  - `python -m ziglang test native/core_simd.zig`: passed.
  - ASan + UBSan builds (`test_eval_hook.py`, `test_p0_safety.py`, `test_portability.py`): **27/27 passed, 0 sanitizer errors** on CPython 3.11.18, 3.13.18, 3.14.10, and 3.15.2.
  - Compiler-free PEP 517 wheel install + stripped-`PATH` `tests/wheel_smoke.py` + `structural_precompiled_kernel_families_compiler_free`: **passed on all 5 CPython versions (3.11–3.15)**.
  - 1 MB C-stack (`ulimit -s 1024`) `RecursionError` parity verified on CPython 3.11, 3.12, 3.14, and 3.15.

#### Five-Version Empirical Benchmark Matrix (Linux x86_64, Zig 0.14.1, each version vs its own stock CPython)

Randomized 7-round medians (`benchmarks/run_benchmarks.py`):

| Metric / Workload | CPython 3.11.18 | CPython 3.12.16 | CPython 3.13.18 | CPython 3.14.10 | CPython 3.15.2 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Geomean (transparent unmodified)** | **9.57×** | **10.95×** | **9.63×** | **9.01×** | **9.25×** |
| Geomean (all workloads) | 4.68× | 5.15× | 4.94× | 4.65× | 4.77× |
| Time-weighted native coverage | 61.0% | 56.2% | 59.0% | 56.7% | 57.0% |
| Scalar guard delta (100k hits) | 42.7 ns | 55.1 ns | 47.9 ns | 62.9 ns | 65.3 ns |
| Warm cache load (hit rate) | 225.49 ms (89%) | 13.36 ms (100%) | 12.87 ms (100%) | 13.38 ms (100%) | 13.08 ms (100%) |
| `clbg_leibniz_pi_200k` | 36.92× | 41.55× | 34.36× | 34.80× | 31.87× |
| `clbg_spectral_step_250` | 25.98× | 37.27× | 26.52× | 23.27× | 19.23× |
| `sieve_primes_100k` | 31.93× | 21.96× | 22.52× | 15.72× | 18.63× |
| `pyperf_fib_recursive_30` | 15.81× | 16.56× | 14.02× | 12.20× | 11.49× |
| `bytes_fnv1a_51kb` | 92.75× | 119.21× | 95.47× | 101.35× | 102.12× |
| `ascii_digit_sum_38kb` | 52.64× | 60.02× | 52.92× | 58.22× | 57.44× |
| `collection_fused_comp_int_50k` | 1.06× (no PEP 709) | 2.92× | 3.25× | 2.93× | 3.06× |
| `collection_dot_zip_50k` | 2.69× | 2.70× | 2.52× | 2.63× | 3.24× |
| `stdlib_colorsys_rgb_to_hsv_50k` | 2.09× | 2.54× | 1.77× | 1.60× | 1.66× |
| `pkg_jsonschema_validate_1k` | 35.35× | 34.15× | 27.33× | 26.01× | 28.45× |
| `pkg_haversine_20k` | 1.27× | 1.13× | 1.26× | 1.13× | 1.26× |
| `pkg_utm_from_latlon_5k` | 0.93× | 0.95× | 0.88× | 0.86× | 0.86× |
| `tier1_simd_parallel_unhex_5k` | 1.37× | 1.50× | 2.41× | 2.15× | 2.26× |
| `tier2_binary_fused_sum_5k` | 4.05× | 5.33× | 3.48× | 4.17× | 4.05× |

*Note*: On CPython 3.11, `collection_fused_comp_int_50k` is not inlined (PEP 709 landed in 3.12), so it falls back to CPython (`0` native hits, `1.06×`) and `warm_cache_hit_rate` is `89%` (8/9 workloads). All other accelerated workloads record verified native hits on all 5 CPython versions.

### Phase 2 & 3 — Windows x64/ARM64, `musllinux_1_2` & Full 40-Wheel CI Qualification

- **Checkpoints**: `0a5c851`, `476d89e`, `a21a76a`, `d92b6cc`, `a94835d`, `3b09e8b` on `feat/portability`.
- **Platform Abstractions & Optimizations**:
  - `native/platform_compat.h`: abstracts `dlopen`/`dlsym`/`dlclose` (`LoadLibraryExA`/`GetProcAddress`/`FreeLibrary`), monotonic timing (`QueryPerformanceCounter`), and compiler attributes.
  - `native/build_native.py`: Windows build compiles `core_entry.zig` via `zig build-obj -target <arch>-windows-msvc` and compiles/links C extensions via MSVC `cl.exe`/`link.exe` (`/O2 /std:c11`, atomic publication via `_atomic_publish`).
  - **Windows Tier 3 Libc-Free Zig JIT (`src/epona/tier3/codegen.py`, `compiler.py`)**: resolves CPython C API symbols at runtime via `GetModuleHandleA("python3XX.dll")` + `GetProcAddress` (zero import-lib / Visual Studio runtime dependency), uses `std.heap.page_allocator`, omits `-lc`, and caps recursive depth at 400 to respect Windows's 1 MB thread stack.
    - **Measured Windows JIT compile improvement**: empty-cache cold compile `67.37 s -> 6.41 s` (**10.5× faster**), warm compile `0.27 s`, emitted DLL size `174,592 B -> 7,680 B` (**22.7× smaller**); full Windows pytest suite dropped from `461.5 s -> 21.6 s` (**21.4× faster**).
  - **Startup regression caught and eliminated**: CI regression gate caught a `+14.3 ms` startup regression caused by top-level `pathlib`/`typing` imports in `src/epona/tier3/pipeline.py`; replacing them with `os.path` restored startup overhead to `6.57 ms` (vs `6.64 ms` baseline).
  - **`musllinux_1_2` qualification**: verified **76/76 passed** locally inside `quay.io/pypa/musllinux_1_2_x86_64` Docker container, plus `cibuildwheel` x86_64 and aarch64 builds + smoke tests across CPython 3.11–3.15.
- **Full CI Qualification Run**: **`48162441691`** (`3b09e8b44976c2e00729dcea5e2145e751bbe1e1`, **10/10 jobs passed**):
  - `Correctness and empirical regression`: **76/76 pytest passed**, `core_simd.zig` passed, 3-pair interleaved regression gate passed (`startup_overhead_ms` 6.57 ms vs 6.64 ms).
  - `Windows native + JIT suite / Python 3.12`: `WIN: True True`, `core_simd.zig` passed, **76/76 pytest passed in 21.56s** (0 skipped).
  - `Windows native + JIT suite / Python 3.14`: `WIN: True True`, `core_simd.zig` passed, **76/76 pytest passed in 21.02s** (0 skipped).
  - `Wheel / ubuntu-24.04 / x86_64`: 10 wheels (`cp311`–`cp315` × `manylinux_2_28` + `musllinux_1_2`), all compiler-free smoke tests passed.
  - `Wheel / ubuntu-24.04-arm / aarch64`: 10 wheels (`cp311`–`cp315` × `manylinux_2_28` + `musllinux_1_2`), all compiler-free smoke tests passed.
  - `Wheel / macos-15-intel / x86_64`: 5 wheels (`cp311`–`cp315`), all compiler-free smoke tests passed.
  - `Wheel / macos-15 / arm64`: 5 wheels (`cp311`–`cp315`), all compiler-free smoke tests passed.
  - `Wheel / windows-2025 / AMD64`: 5 wheels (`cp311`–`cp315`), all compiler-free smoke tests passed.
  - `Wheel / windows-11-arm / ARM64`: 5 wheels (`cp311`–`cp315`), all compiler-free smoke tests passed.
- **Status**: **Accepted** — ready for PR and merge to `main` to publish the 40-wheel release.

## Transparent JSON feasibility follow-up

The branch from `perf/mathematical-frontier` at `e533920` profiled the stock native JSON paths and tried direct ASCII encoding into CPython's existing Unicode writer. It kept the private-API probe in the experiment harness after it missed the representative performance gate. Raw native profiles, full materialization comparisons, application timings, negative results and differential contracts were preserved. [Feasibility report](../../docs/research/TRANSPARENT_JSON_FEASIBILITY.md)

## Repeated-schema JSON decoding

The mathematical program transformation branch from `badc6e5` reused the pinned JSON profiles and workloads. A bounded document-local name plan improved warm Django signing deserialization by 1.27× against the identical-source scanner. The same comparison was 1.03× for Requests and 0.95× for the numeric Canada control. The decoder passed differential tests and ASan/UBSan at the pinned version. Runtime adoption remains gated on unrelated application gains and portability. [Structural JSON implementation, measurements, and qualification](../../docs/research/STRUCTURAL_JSON_DECODING.md)

An optional mixed-layout cache reused 6,739 additional canonical key objects per Twitter decode. The follow-up measured 1.11× warm improvement against the identical-source control for Twitter and an inconclusive 1.05× for Requests. Incremental confidence intervals against the ordered plan crossed parity. Both prototypes and the targeted negative results remain in the harness. [Mixed-layout cache](../../docs/research/STRUCTURAL_JSON_DECODING.md#mixed-layout-follow-up)

## Compiler-free VM register coalescing

The committed dynamic instruction census guided a shared slot/register frame and bounded block-local liveness. Snapshot guards, single-use producer forwarding, and copy propagation reduced physical copies. The final ten-case warm geomean was 1.337× against `badc6e5` and 1.298× against the same-source separate-slot VM. Earlier variants missed the 1.30× target. Same-source controls, cold performance, memory, native hits, offline proof, compiler-free installation, and sanitizer qualification are recorded in the checkpoint. [Coalescing implementation and results](../../docs/research/VM_REGISTER_COALESCING.md)

## Newton differences and additional mathematical gates

A guarded scalar-evolution probe recognizes a triangular induction expression in the unchanged spectral norm workload. The finite-difference variant adds a paired 1.28× warm speedup over the coalesced VM and passed the offline parity and induction identities, differential tests, and sanitizer checks. Runtime adoption is deferred with one application exposure. The checkpoint records applicability and acceptance decisions for other recurrence algorithms, monoid aggregation, symbolic automata, polyhedral scheduling, offline simplification, and recursion. [Mathematical program transformation decisions](../../docs/research/MATHEMATICAL_PROGRAM_TRANSFORMATION.md)

## Exact numeric conversion probes

The pinned JSON source harness independently measured Eisel–Lemire, Dragonbox, reciprocal integer extraction and the Champagne Gareau–Lemire IFMA method. Eisel–Lemire was 2.57× warm on Canada. The structural and numeric paths combined to 2.53× on repeated numeric records. Dragonbox was 2.48× on numeric JSON encode, and the stand-alone integer gains were smaller. Exact text and bitwise parse contracts passed. The checkpoints retain the prototypes and paired samples without changing the packaged codec. [Exact numeric conversion](../../docs/research/EXACT_NUMERIC_CONVERSION.md)

## Generalized scalar evolution

A bounded typed-IR pass generalized the triangular experiment to degree-two and degree-three expressions, constant strides, shared Newton differences and guarded invariants. A separate CFG lowering uses affine-map composition for logarithmic affine recurrences and progression accumulation. Spectral norm measured 1.44× warm and 1.16× process speedup over the coalesced VM in the final paired run. Offline identities, 876 differential inputs and ASan/UBSan passed. [Generalized scalar evolution](../../docs/research/GENERALIZED_SCALAR_EVOLUTION.md)

## Invocation-scoped prepared VM sequences

The spectral norm census guided an isolated prepared-map build that unboxes a sequence once per 130-row pass. The same-source batched control still unboxes each row, isolating the effect of reuse. Warm unboxing fell 130-fold and the paired warm speedup was 1.36× over that control and 1.47× over the transparent generalized VM. PyPy's paired warm lead was 2.05× in the final run. Exact results, mutation and dependency guards, and sanitizer checks passed. [Prepared VM sequence results](../../docs/research/VM_PREPARED_SEQUENCE.md)

## Native decimal conversion integration

The experimental `enable_decimal_json` flag shares Zig's binary64 primitives between the default JSON paths and Tier 2 schema ingestion. On the paired Canada corpus, decode improved 1.73× and encode 5.66× versus flag-off Epona. The portable decoder retained 65% of the source-probe throughput while the integrated writer was 1.85× faster than the Dragonbox source probe. [Integration results and parity boundaries](../../docs/research/NUMERIC_INTEGRATION.md)

## Experimental scalar evolution integration

`enable_scalar_evolution` enables Newton and affine lowering in the ordinary Tier 3 optimizer with its own manifest namespace. Spectral norm was 1.46× over flag-off Epona, and the warm recurrence and cubic results tracked the research path. First-use compilation adds cold import cost, so the default remains off. [Integrated scalar evolution](../../docs/research/GENERALIZED_SCALAR_EVOLUTION.md#runtime-integration)

## Transparent prepared sequence integration

The CPython 3.12 experimental `enable_prepared_sequences` flag automatically recognizes a checked repeated-call comprehension and attaches a guarded Tier 3 specialization. Unmodified spectral norm gained 1.56× versus generalized scalar evolution alone and tracked the explicit prepared research adapter. The four warm calls each sample recorded 160 native prepared invocations and 20,800 row evaluations total. [Transparent integration](../../docs/research/VM_PREPARED_SEQUENCE.md#transparent-integration)

## Release build repair

Existing main CI reported missing Windows compiler-rt division helpers, a stale compiler-free bitwise smoke assertion, and cold installation above the startup gate. The Windows build now bundles the helpers, the smoke test exercises both supported VM bitwise execution and genuinely unsupported text fallback, and Tier 1 avoids loading annotation-only typing or Ape-only weak references during startup. The release gates retain their thresholds. [CI evidence and local verification](../../docs/research/RELEASE_BUILD_REPAIR.md)

## Shared SIMD string classification

The native byte-class search was tested as a guarded scan of the remaining code units in the pinned JSON decoder, with baseline SIMD and runtime AVX2 dispatch. The long-string fixture improved 2.25× over the identical-source control and 1.20× for the complete process. The 12-case JSON median was 1.00× with or without the mixed-layout decoder. Preserve the kernel and raw measurements in research and reject runtime integration on this evidence. The checked bridge passed differential and sanitizer tests, and the AArch64 classifier passed its Zig tests under emulation. The fully materialized comparison includes fastsimdjson 2.2.0. [Implementation and paired results](../../docs/research/SIMD_STRING_SCANNING.md)

## Single-pass HTML escaping of short strings

The shared HTML writer used the existing stack buffer for strings at most 64 UTF-8 bytes, avoiding sizing on strings that needed escaping. The paired warm speedups over current Epona were 1.06× for Jinja2 and 1.01× for Django, with both intervals spanning parity. No clear complete-process gain justified adopting the candidate. The separate Unicode fallback repair preserves lone surrogates through the ordinary HTML path. [Candidate and results](../../docs/research/SHORT_HTML_ESCAPE.md)

## Complete-kernel precedence over scalar evolution

Independent Windows CPython 3.12 wheel measurements reported 120 ns for the closed-form squares kernel and 593.12 µs for the experimental Newton VM plan. The main-based fix matches complete kernels after canonicalization and before finite differences, rechecks after a successful rewrite, and retires the original experimental manifest namespace. Prepared rows continue to lower through the VM ABI. Compiler-free tests assert selected kernels and real hits for quadratic and cubic sums and powered recurrences. The enabled polynomial test reproduced VM selection on main and passed with the fix.

Seven paired Linux x86-64 CPython 3.12.14 processes per mode ran `squares(100000)` with identical outputs. Median warm call times were 4.92 ms stock, 199 ns default main, 1.10 ms experimental main, 197 ns default candidate, and 196 ns experimental candidate. Both candidate modes logged `core.direct.poly_range_sum` and 200 native hits across the timed batch per process. The paired samples include first-call and complete-process measurements. [Raw squares timings](../competitive/results/optimization-precedence-squares.json)

## Literal SIMD byte counting

The typed matcher resolves the element predicate through the same literal-or-parameter operand format used by affine and polynomial kernel plans. The direct capsule binds the one-argument function's literal and calls the existing SIMD byte counter. Runtime needles retain their direct path. Exact bytes and bytearray buffers are acquired on each call with the GIL held. Tests cover both comparison orders, out-of-range constants, empty and vector-boundary lengths, buffer mutation, and an overriding bytes subclass. The matcher declines runtime-needle plans when the argument slot is reassigned.

Seven fresh paired CPython 3.12.14 blocks counted byte 65 in a 65,536-byte input with exact result parity and 200 native hits per accelerated batch. Main took 1.24 ms per warm call in the default VM and 1.23 ms with scalar evolution. The literal capsule took 6.27 µs and 7.25 µs respectively. The worker reuses the earlier timing fixture's function name in the capture. Ordered byte searches and bitwise reductions have distinct result contracts. Filtered reductions and early-exit searches share comparison normalization and keep their existing threshold domains. [Raw byte count timings](../competitive/results/optimization-precedence-count-bytes.json)

## Experimental JSON telemetry

The native decimal bridge reports successful documents on encode and successful float conversions on decode. It records attempts, fallbacks and successfully processed bytes. Detailed guard reasons are opt-in. Five paired level-1 runs against experimental main retained parity on the existing JSON fixtures. Warm medians of the paired speedups were 1.03× for Canada encode, 1.00× for Canada decode, 1.14× for the small API fixture and 1.01× for Unicode encode. Complete-process ratios ranged from 0.99× to 1.01×. These timings do not qualify a new general dispatch threshold. [Paired timings](../competitive/results/optimization-precedence-json-telemetry.json) · [Counter definitions](../../docs/research/NUMERIC_INTEGRATION.md#runtime-counters-and-dispatch)

## Backend selection diagnostics

Complete mathematical and structural matches decide algorithmic precedence before local lowering. The cold JIT heuristic accounts for estimated allocation sites, output boxing and dependency guards alongside existing operation, unboxing and specialization costs. These estimates explain the admission decision and are not measurements of individual machine instructions. The verified VM uses the existing compiler-free path. Focused kernel, VM, JIT, cached manifest and prepared sequence tests passed. The combined regression suite supplies the application performance gate. [Pipeline](../../docs/ARCHITECTURE.md#tier-3-compilation-pipeline-srceponatier3)

## Combined optimization qualification

The installed-wheel smoke test runs the independent squares, bitwise, byte count and reduction fixtures with defaults, each experimental feature, and all features together. The paired Linux runs verified the desired native kernels and matching results. Longer follow-ups recorded 1.00× and 0.99× warm on the existing reduction and bitwise paths. The complete-process bitwise measurement remained lower and is documented with the startup control. The operation lab passed its subprocess, instruction-counting, and JIT disassembly checks. [Paired results and qualification](../../docs/research/OPTIMIZATION_PRECEDENCE.md)

## Tier 3 admission census

The guarded region branch from `e80997b` adds opt-in admission diagnostics. A separate stock CPU profile joined against native screening and actual compile decisions attributes the lack of native execution in local Pygments, Packaging, Babel and OpenPyXL diagnostics. Generator frames, argument representations, and call signatures dominate. The four cases retained exact output digests and recorded zero native hits. [Workloads and admission evidence](../../docs/research/GUARDED_REGION_ADMISSION.md)

## Adaptive set algebra on `perf/optimization-precedence`

Baseline `ee4e25e930d64b546c1a33ff9ab18f52c17c2ede` retains the combined qualification. The independent M1 probe sampled the 128 largest top-level standard-library `.py` files, tokenized `NAME` identifiers and requested 8,128 distinct pairs over a 12,216-key universe. Its NEON path took 7.262 ms to prepare and 0.894 ms warm. Python sets took 37.654 ms and Python integer bitsets took 7.131 ms to prepare and 2.214 ms warm. The density sweep held the configured universe fixed and measured full costs at each density. [Original probe](../competitive/bitset_reference.py) · [Independent raw samples](../competitive/results/bitset-independent-m1.json)

### Checkpoint 1 — Native preparation

Hypothesis: mapping exact keys with the hashes already stored in CPython set tables removes Python dispatch and duplicate key hashing from preparation. The version-specific GIL-enabled hook traverses the tables, bounds probe lengths and input sizes, and exports an invocation-local numeric snapshot to the abi3 core. Supported families are exact strings, exact bytes, and signed 64-bit integers with Boolean equality. The snapshot owns its storage and holds zero Python key references. Dense rows are padded to 128 bits. Mixed families, subclasses, large integers and excessive hash collisions decline preparation.

The Apple Silicon CPython 3.12.12 capture times construction and disposal, including validation, indexing, allocation and dense construction. It excludes tokenization and diagnostic export. Native dense preparation took approximately 0.9 ms, compact IDs 0.85 ms and reference Python integer conversion 7.2 ms. Dense payload size was 197,124 bytes versus 1,694,720 bytes for the original set objects and tables. The original sets remain live during preparation. These payload figures exclude temporary allocation and allocator overhead. On this input the mapping table alone reserves 1,572,864 bytes during preparation. Exact output parity was checked for all 8,128 pair counts using the exported dense rows. The focused tests cover dummy slots, mutation across calls, key ownership, Unicode, bytes, Boolean/integer equality, collision fallback and rejected custom keys. This checkpoint exercises native preparation explicitly. Transparent dispatch and kernel timing follow in later checkpoints. [Preparation harness](../competitive/bitset_algebra.py) · [Raw preparation samples](../competitive/results/bitset-preparation-m1.json)

### Checkpoint 2 — Dense native algebra

On the same 128-file input, all 8,128 results matched through the checked native pair bridge. Warm medians including result boxing were 0.264 ms for Zig SIMD, 0.285 ms for scalar-source Zig compiled with LLVM optimization, 2.128 ms for Python integer bitsets, and 37.823 ms for Python sets. Directly measured complete medians were 1.265 ms for SIMD, including pair validation and row preparation, and 9.339 ms for the integer baseline. Preparation alone was 0.894 ms for dense rows and 0.076 ms for normalized pair indices. The SIMD path ran one native batch per sample invocation with no fallback. These are explicit prepared-region calls, before transparent dispatch.

The ARM64 ReleaseFast vector loop lowers to `AND`, `CNT`, byte-lane accumulation and widening `UADDLV`. Four accumulators process up to 28 vectors before widening, bounding each byte lane to 224. Odd word tails use scalar source. Explicit `u64` vectors (0.715 ms) and wide halfword accumulation (0.446 ms) lost to the unrolled byte-loop variant. LLVM also vectorizes the scalar-source control. Baseline x86-64 assembly uses SSE2 integer operations including `PAND` and `PSADBW`. Execution was measured on ARM64. AVX2 and AVX-512 dispatch await x86 performance evidence. The C bridge verified negative, duplicate and Boolean indices, result types, invalid input rejection and all seven count or relation operations. Zig tests exercised materialization, membership, odd tails and lane overflow bounds. [Raw kernel samples](../competitive/results/bitset-kernels-m1.json)

### Checkpoint 3 — Adaptive representation

Stock execution admission estimates input scanning, membership indexing, pair validation and estimated Python work before allocating the universe. After preparation, a sampled batch cost compares sort and bitmap construction, operation count, cardinality imbalance, the compact universe, estimated cache footprint and the target's SIMD cost. The common Zig batch handles dense, sorted sparse and mixed rows. Sparse rows use galloping for imbalanced pairs and a merge for balanced pairs. The dense interim storage budget is 32 MiB.

Five interleaved Apple Silicon samples per case and exact result parity cover 21 shape and reuse combinations. The model declines all single-pair workloads, the source corpus at 64 requested pairs and a large sparse control where preparation costs more than stock. On all 8,128 source pairs it selected dense and completed in 1.254 ms. On the wide-sparse 8,192-pair case it selected sparse and completed in 1.904 ms versus 3.787 ms for forced dense and 9.814 ms for stock. Forced mixed validates the sparse/dense kernel but did not establish a consistent win in this sweep. Two 64-pair controls show profitable complete conversion that the conservative admission estimate declines. These results calibrate this host's model and leave broader crossover qualification open. [Raw adaptive samples](../competitive/results/bitset-adaptive-m1.json)

SIMD posting-list intersection and Roaring-style per-chunk encodings are candidates for wider or clustered universes. The source data has a 12,216-key compact universe, so a 16-bit Roaring partition would put each row's entire vocabulary in one chunk. Sorted sparse was over six times slower than dense on the full source batch, including conversion. This sweep does not justify adding a packed-array SIMD or chunked container dependency to the runtime. [SIMD posting-list study](https://arxiv.org/abs/1401.6399) · [Roaring implementation study](https://arxiv.org/abs/1709.07821)

### Checkpoint 4 — Transparent prepared regions

An unchanged PEP 709 comprehension reached the compiler-free Tier 3 prepared set path. The full bytecode and exception cleanup must match, and `len` binding, exact container/index protocols, allocation budget and profitability are guarded. A native invocation checks pairs and builds the keyed snapshot with the GIL held, and elides intermediate set objects for scalar results. Set-valued escape paths remain in CPython. Targeted tests verified native hits for the operator and method forms, set mutation across runs, duplicate and negative indices, custom operators, single-use fallback, exception ordering and global rebinding.

Five fresh-process `epona lab` blocks on CPython 3.12.12 matched stock first and last result digests. Stock versus accelerated median first-call times were 37.367 and 37.555 ms, warm full-region times were 37.716 and 1.288 ms, and complete process times were 1,446.6 and 398.7 ms for one first call, five warmup calls and 24 timed calls. All five accelerated blocks recorded 24 warm native hits and zero warm guard failures. Inspection identified dense ARM64 NEON and an estimated 1.469 ms preparation cost. The warm full-region measurement includes fresh preparation on every call. This validates an unmodified workload on the measured interpreter and hardware. [Lab samples and inspection](../competitive/results/bitset-transparent-m1.json)

### Checkpoint 5 — Requested incidence Gram entries

The batch can split low-frequency elements into inverted postings and high-frequency elements into compact dense rows. The planner compares estimated preparation, postings pairs and dense word work against the representation plan. It limits row count, triangular scratch space, dense memory and pair accumulation. Only requested off-diagonal entries are updated. Diagonal counts use row cardinality, and reversed and duplicate requests scatter to their original positions. Exact `u32` counts are bounded by the compact universe. Perturbing collision probes with additional cached hash bits avoided a false preparation miss on the skewed exact-integer control while retaining the collision-work bound.

Seven interleaved samples matched every requested result across stock sets, Python integer masks, native strategies and SciPy 1.18.1 CSR with exact `int64` entries. On the source workload dense and adaptive hybrid both took 1.258 ms complete. Pure inversion took 1.311 ms and SciPy took 3.090 ms complete and 2.142 ms with the incidence CSR already built. On the rare-key workload, adaptive inversion took 0.557 ms versus 0.961 ms dense and 0.605 ms complete SciPy. SciPy was faster warm at 0.270 ms. On the skewed workload the hybrid took 0.619 ms versus 1.015 ms dense, 0.954 ms inversion and 3.490 ms complete SciPy. SciPy conversion starts from the same native compact identifiers, copies CSR storage and includes Python result materialization. It computes the full Gram matrix before extracting the requested results. [Raw incidence samples](../competitive/results/bitset-gram-m1.json) · [SciPy CSR API](https://docs.scipy.org/doc/scipy/reference/generated/scipy.sparse.csr_matrix.html) · [GraphBLAS specification](https://graphblas.org/)

### Checkpoint 6 — Graph, compiler and constraint workloads

The unchanged overlap comprehension exercised the same runtime on real Les Misérables graph neighborhoods, installed dependencies, repository document tokens, Epona compiler def/use sets and generated time-domain compatibility constraints. Five interleaved blocks reused identical Python inputs and compared stock, Epona with the set feature disabled and adaptive Epona. All outputs matched. Adaptive medians were 0.047 ms versus 0.307 ms stock for graph neighborhoods, 0.006 versus 0.017 ms for dependency overlap, 0.347 versus 3.142 ms for documents, 3.510 versus 12.845 ms for the compiler def/use census, and 0.292 versus 8.548 ms for constraint support counts. The first constraint block recorded nine guard failures and zero hits. Its four other blocks recorded all 36 hits. Every other adaptive case recorded a hit on every timed call. The def/use workload screens shared variable names within functions. A whole compiler fixed point and a full constraint solver remain outside these measurements.

An explicit DAG research entry point reuses the existing CSR builder and native bitset union in reverse topological order. On the 26-vertex installed-dependency condensation DAG it matched descendant counts in 0.00170 ms versus 0.0400 ms for repeated NetworkX traversal, including CSR conversion and result dictionaries. Tests verified a 137-vertex directed graph, isolated and empty graphs, missing neighbors, back-edges and self-loop guards. Cyclic graphs use caller fallback. [Workload code](../competitive/set_workloads.py) · [Raw application and DAG samples](../competitive/results/bitset-workloads-m1.json)

### Checkpoint 7 — Mathematical frontier assessment

The research ranking ties semirings, associative windows, abstract interpretation, bit-parallel dynamic programming and offline rewrite discovery to ordinary Python patterns and exact correctness gates. It distinguishes the measured prepared algebra and DAG results from potential wider compiler and constraint workloads. [Ranked research assessment](../../docs/research/ADAPTIVE_SET_FRONTIER.md)

### Checkpoint 8 — Consolidated qualification

The core and eval hook build passed on Apple Silicon with CPython 3.12.12. The complete local pytest suite passed. Native dispatch tests cover both the unchanged inlined comprehension and an explicit append loop. The wheel smoke test asserts set native hits and stock fallback for insufficient reuse, in addition to the existing optimization-precedence checks. Local full-suite runs exposed two baseline macOS gaps. Zig 0.14.1 rejected the old Darwin dynamic-link flag, and the default monotonic clock had 1 µs resolution on this host. The candidate uses Zig's supported Mach-O option and the raw monotonic uptime clock. Hypothesis installs a GC timing callback, so the set tests isolate that process-wide callback to exercise native dispatch and separately verify callback-triggered fallback. [Apple clock API](https://developer.apple.com/documentation/driverkit/mach_absolute_time?changes=l_1)

Independent allocation runs kept the original 1,694,720 bytes of Python sets and tables live. Stock's peak additional traced memory was 70,184 bytes. Explicit dense preparation retained a 197,124-byte numeric payload plus its result list, and temporarily peaked at 1,692,552 additional traced bytes. Adaptive invocation-local preparation peaked at 1,757,760 additional traced bytes and retained only the result list and call overhead. An uninstrumented adaptive process raised its RSS high-water mark by 1,327,104 bytes during the call. `tracemalloc` covers Python allocator domains, and OS RSS captures a process high-water mark including native allocation and page residency. [Separate allocation samples](../competitive/results/bitset-memory-m1.json)

The optional pinned FASTA control compares exact 8-mer set overlap over 191 windows from the complete *Saccharomyces cerevisiae* S288C chromosome I reference. All 18,145 pair counts matched. The adaptive hybrid median was 9.510 ms versus 368.622 ms stock with 12 native hits across 15 timed calls. The fixture records the FASTA checksum. It measures exact set incidence and leaves edit-distance matching for a separate experiment. [NCBI RefSeq NC_001133.9](https://www.ncbi.nlm.nih.gov/nuccore/NC_001133.9) · [Expanded workload samples](../competitive/results/bitset-expanded-m1.json)

## Guarded region admission and sequence truthiness

The campaign starts from `e80997b`. An opt-in audit joins profiler code objects to Tier 3 screening, hotness, type, binding, dependency, profitability and native execution decisions. The four pinned library fixtures have zero native hits. The diagnostic census identifies generator rejection in Pygments and object argument and call-shape barriers in Packaging, Babel and OpenPyXL. A separate unmodified NetworkX Jaccard call has zero native hits and fails at the `set` binding before it can lower graph operations. [Census and CPU attribution](../../docs/research/GUARDED_REGION_ADMISSION.md) · [Jaccard census](../competitive/results/guarded-region-jaccard.json.gz)

Exact sequence truthiness reuses the existing compiler-free VM and produces native hits on three focused controls. Warm speedups over main are 2.38–2.93×. The unchanged local library panel yields a 1.003× warm and 1.010× full-process geometric mean against main, with no attributable native speedup. The focused Packaging repeat leaves a modest regression unresolved. No new prepared-set projections, automata, associative kernels or package hooks were accepted. The research backlog records the reachability and semantic requirements for each candidate. [Paired evidence and decisions](../../docs/research/GUARDED_REGION_FRONTIER.md)

Seven paired local control processes compared the archived `ee4e25e` branch baseline and the combined candidate. Median import was 0.625 ms baseline versus 0.601 ms candidate, and install was 2.438 ms versus 2.429 ms. Unsupported formatting was 101.08 ns versus 102.02 ns, and unsupported dictionary access was 53.43 ns versus 54.20 ns, with zero native hits. The candidate's existing bitwise JIT control compiled in 1,709.331 ms from a cold toolchain cache and 241.719 ms with a warm toolchain. Compiler-free cache attachment in a new process took 1.200 ms. The local installed CPython 3.12 wheel passed with Zig absent, and the 29 set and DAG tests passed on local GIL-enabled 3.13.9 and 3.14.0 builds. [Paired local controls](../competitive/results/bitset-local-controls-m1.json)

Assembly-only x86-64 builds selected `VPSHUFB` plus `VPSADBW` at `x86_64_v3` and `VPOPCNTQ` with `x86_64_v4+avx512vpopcntdq`. The compiler-free wheel retains baseline SSE2. An x86 host is required to qualify runtime feature dispatch and establish whether either optional instruction set improves complete workload cost.

Hosted run `48723344908` passed the full correctness and empirical regression job, both Windows native/JIT jobs, and all six compiler-free wheel jobs at `b15ce9c3cbc2d50e290518481347f3a3e8ef18ff`. The downloaded artifacts contained exactly 40 wheels with both native modules in every wheel and all five GIL-enabled CPython versions per target. The empirical gate used three interleaved baseline/candidate pairs. Its stock-normalized median ratios ranged from 0.990 to 1.052 and the startup metric moved from 5.04 to 5.01 ms. The paired Windows fixture preserved complete mathematical-kernel precedence with 167.5 ns warm squares under all experimental flags and verified literal byte SIMD, bitwise VM and reduction dispatch. The local final suite reported 156 passed and 3 skipped. `abi3audit` found zero ABI version mismatches or violations on the CPython 3.11+ limited-ABI core. Publishing jobs were skipped on the feature branch. [Hosted run](https://github.com/mewmix/epona/actions/runs/48723344908) · [Archived Linux and Windows gate inputs](../competitive/results/bitset-hosted-qualification.json.gz)

## Guarded object lookup from `94026c7`

The supplied independent corpus is now checked in with original SHA-256s and historical version metadata. An opt-in CPython 3.12 path uses typed lookup regions, exact class and binding guards, and the existing native-capsule dispatcher. With the same pinned Babel 2.19 workload, it recorded 4,504 native lookups per call and median paired gains of 1.058× warm and 1.019× process against the previous branch tip. The cache-hit-only pilot slowed the workload. Packaging, NetworkX Jaccard and Pygments still record zero native hits. [Qualification and decisions](../../docs/research/GUARDED_OBJECT_LOOKUP.md) · [Original corpus](../independent/README.md)

## Automatic indexed aggregation from `595ff96`

### Numeric snapshot and execution

Hypothesis — repeated equality, interval and separable integer sums can amortize one validated snapshot per call. The hook reuses the bounded set key table for equality. The core consumes numeric arrays and uses Zig grouped sums, sorted prefixes or wide SIMD-backed reductions. On Linux x86-64 CPython 3.12.14, Zig 0.14.1 and GCC, the private bridge passed eight seeded differential cases (15 comparisons each), callback and lifetime checks and the existing prepared-set controls (37 passed, one optional NetworkX skip). No automatic dispatch or performance credit at this checkpoint.

### Complete-region admission

The matcher shares the prepared-set signature and GC guard, watches builtin sum and attaches a guarded callable before iterative lowering. It accepts only two sequence domains and two complete iterators, disjoint from the existing complete range and recurrence substitutions. Fifty randomized automatic calls across five workloads each recorded one hit with exact result and type parity. Small, empty, callback, float, oversized integer, shadowed builtin and malformed-row controls exercised fallback. Targeted aggregation, set, prepared, IR/math, scalar evolution, differential fuzz, eval hook, admission and affine suites passed (90 tests, same build environment). Performance qualification follows separately.

### Complete workload qualification at `8c67c15`

The first representation qualified without additional patterns. Five randomized blocks on Linux x86-64, CPython 3.12.14, Zig 0.14.1 and GCC 14.2 matched all digests against stock and current main `595ff96`. The median fresh worker, including startup, input decoding, cold scans, attachment and small controls, took 174.46 ms versus 2,360.82 ms stock and 1,818.58 ms main (13.53× and 10.42×). The one-block ten-call pilot reached only 7.12× and 6.27×. The qualification uses 20 calls at each eligible size. It excludes parent-side fixture extraction. The candidate recorded 1,080/1,080 eligible warm hits across stdlib symbol counts, historical volume windows, dependency metadata and price projections. Main's VM already accelerated the projections. Quadrupling both dimensions cost 4.7–5.4× candidate versus 14.9–16.6× stock. The 4 × 3 controls stayed in Python with 20,000 guard misses and cost 1.5–2.1× stock.

The existing paired controls measured main/candidate median import at 0.707/0.839 ms, install at 2.557/2.340 ms, unsupported formatting at 127.46/124.91 ns and unsupported dictionary access at 72.14/72.55 ns with no native hits. The independent bitwise JIT control took 164.71 ms cold, 96.00 ms with a warm toolchain and 0.897 ms for cached attachment. The full local suite passed 191 tests with three optional dependency skips (Jinja2/MarkupSafe, Django and eth_utils). No hosted campaigns were requested. [Methods, scaling, raw samples and controls](../../docs/research/INDEXED_AGGREGATION.md)

## Immediate mathematical specialization from `72b885d`

### Prepared admission

Hypothesis — a bounded cold check can avoid the first quadratic scan without triggering ordinary compilation on an early miss. The hook now probes the existing prepared matchers for nested domains with at least 8,192 potential visits or 128 set pairs. Tiny batches can grow into eligibility. Warm batch size and aggregation cost checks precede Python dispatch. The first eligible calls for grouped sums and set overlap recorded one hit apiece under a loop threshold of 20. A wrapper counter remained unchanged across tiny declines. The aggregation, set, admission and hook suites passed 64 tests on CPython 3.12.14 with a writable Epona cache. A first run without a writable cache failed four unrelated JIT assertions. Timings are reserved for the combined qualification.

### Normalized reduction regions

The normalized bytecode frontend now locates the inner reduction and projects a single candidate. A reconstructed structural signature must match every instruction, jump, slot, typed constant and exception entry in the outer function and optional generator. Range terms reuse the existing IR polynomial proof and affine, floor or polynomial kernels. Generator frames themselves remain interpreted on a miss. The full local suite passed 197 tests with the three optional skips from the preceding campaign. After bounding namespace inspection, 96 targeted tests passed, including random descending ranges, large coefficients, empty ranges, zero steps and divisors, reordered predicates, generator monitoring and shadowed builtins. The four original indexed functions each recorded a first-call native hit in the initial probe. Combined qualification below.

### Captured coefficient order

The supplemental first-hit check initially rejected the affine generator with parameters `scale, bias`. CPython orders free variables lexically, so the verifier needed to preserve the original name ranks while retaining the positional native operands. The corrected generator and an added regression test passed alongside the aggregation and arithmetic suites (44 tests). All seven supplemental workloads subsequently recorded first-call hits in five fresh candidate workers. The change is confined to range recognition and leaves the indexed measurements at `a44b054` applicable to that path.

### Paired immediate qualification

The unchanged indexed panel retained the prior input digest, three sizes, 20 eligible calls per size and 4 × 3 declines. Median complete process across five shuffled blocks was 2,427.57 ms stock, 1,863.08 ms main (`595ff96`), 181.73 ms previous (`72b885d`) and 85.60 ms immediate (`a44b054`). First hits rose from 0/20 to 20/20, warm hits stayed at 1,080/1,080 and all 20,000 tiny calls declined native execution. Small-control median overhead was 11–60 ns above stock. The two smaller warm projection cases slowed by 10–14% against previous. All four full-size warm medians improved. Unsupported formatting and dictionary lookups recorded zero hits and medians of 123.74 and 71.81 ns. The separate existing JIT control measured 144.24 ms cold, 110.59 ms with a warm toolchain and 0.856 ms cached attachment.

The supplemental panel including the lexical capture fix (`6be0967`) recorded first hits on 35/35 calls versus 5/35 at `72b885d`. The final local suite passed 197 tests with three optional skips. No hosted campaign was launched. [Methods, per-workload results, limitations and raw samples](../../docs/research/IMMEDIATE_MATH.md).

### Bounded scalar replacement on 252afb2 (CPython 3.12.14, x86-64 Linux)

Hypothesis — threading numeric SSA registers through straight-line helpers can
remove allocation and per-row dispatch without changing the expression order.
The diagnostic is `tests/test_unboxed_regions.py::calculate(list(range(20000)))`
loaded with runpy. Four warmups, collect, seven groups of 15 calls, mean ms
per group, identical integer -39998666566570000. Local sequential runs,
compiler disabled. These are mechanism checks, not application results.

| runtime | raw group means in ms | median | hits in 109 invocations |
| --- | --- | ---: | ---: |
| CPython | 5.3382 5.4436 5.97 5.4114 5.361 5.386 5.4048 | 5.4048 | — |
| 252afb2 | 5.7187 5.6644 5.6659 5.7186 5.5874 5.8174 5.6833 | 5.6833 | 0 |
| region | 0.4818 0.4717 0.477 0.5107 0.4976 0.4872 0.4715 | 0.4818 | 108 |

One VM call covers three helpers, a pair, fixed-key dict and aliased list.
The existing bytecode interpreter lifts helper locals directly into the caller.
Only statically projected, block-local numeric products of at most eight fields
are admitted. An initial recursive lifter closure retained helpers until cyclic
GC. Passing the recursion target explicitly removed this edge. Weak callback
and code guards now preserve immediate destruction after rebinding. Mutation,
escaping products, uncertain identity and callbacks stay in CPython.
76 targeted tests passed across unboxed regions, aggregation, IR VM and math,
semantics guards, P0 safety and eval hook. Includes randomized input, local
monitoring, unused division by zero, arbitrary precision, reference lifetimes
and transitive helper replacement. Guarded regions currently require 3.12.

### Virtual binary rows and guarded numeric regions

Hypothesis — removing per-record Python tuple creation and unpacking can move
the supplied packet application from zero coverage to one VM hit per call.
[Methods, medians, raw samples and boundaries](../../docs/research/UNBOXED_REGIONS.md).
Against 252afb2, seven-block paired medians were 4.56× warm and 1.28× process
at 12 calls, 4.46× warm and 2.53× process at 250. Disabling the VM returned
the sustained process median to 424.00 ms versus 167.89 ms enabled. All 250
calls hit natively in every enabled worker. Second-call compilation cost
2.56 ms in the sustained panel. The regex control declined throughout and
lost 4% warm against 252afb2, while the sensor control retained all its hits
with a 1.2% paired warm regression. Neither showed a meaningful process gain.
An early lowering decoded every field and converted the same masked integer
to bool twice. Dead-field removal and interval propagation eliminated both.
Local CPython 3.12 suite passed 206 with three optional skips (Django,
Jinja2/MarkupSafe, eth_utils). Cases include random buffers, reinitialization,
late misses, big endian, IEEE order, changed builtins and transitive calls.

### Dictionary projection over the existing record VM

The hypothesis was that reusing checked record reads and replacing a private
filtered list by its sum and count would repay per-call field validation.
[Methods, timings, raw samples and reproduction](../../docs/research/UNBOXED_REGIONS.md#projecting-dictionary-rows).
Retained on CPython 3.12.14 after seven paired blocks. Relative to 24c298f,
the unchanged 50k-row list and tuple fixtures improved 1.330× and 1.318×
in complete processes. Including JSON decoding improved 1.069×. Each gained
35 native calls from zero with no other native functions. All outputs
matched stock. Packet process performance was 1.002× and warm was 0.981×
with 120/120 hits. The 32-row control stayed in Python at 0.980× process.

Rejected unconditional projection for multi-column filters with many zeros.
At 1% selectivity the pilot was 0.799× warm and 0.904× process. A bounded
IR-directed sample restored 1.002× warm with zero hits, but the initial
compile still left the process at 0.984×. The extended local suite passed
217 tests. Three optional tests skipped for missing Jinja2/MarkupSafe,
Django and eth_utils. Coverage includes immediate math, indexed aggregation,
record mutation, heterogeneous fields, identity, callback and exception
order, and changes in selectivity after attachment.

### Algebraic frontier — generator admission

The previous workload census found three first-call native-hit failures on
CPython 3.14.10. Its compiler can omit the leading None constant. Supporting
the generator in either of the first two slots in both admission checks
restored those hits. The existing test_aggregation and test_admission suites
passed 24/24 on both 3.12.14 and 3.14.10, including monitoring, shadowing
and differential controls. No performance claim from this admission check.
See [research scope](../../docs/research/ALGEBRAIC_COMPLEXITY_FRONTIER.md).

### Algebraic frontier — moment projection pilot

Hypothesis: recovering a bivariate quadratic and summing its inner powers
once removes repeated scans without another execution subsystem. Added a
--moments panel to the existing indexed runner. One 3.12 block at the
implementation checkpoint measured 1465 ms stock, 968 ms main and 80 ms
candidate. All eligible candidate calls hit, all 4 × 3 batches declined.
The tiny squared-error control slowed (1.82 µs vs 1.29 µs stock).
[Raw pilot](../competitive/results/moments-pilot.json.gz) predates the
implementation commit, so its candidate HEAD denotes the parent. Qualification
follows separately. The initial broad 3.12 run had 11 JIT hit failures with
the default cache path. Setting EPONA_CACHE_DIR to a writable temporary
path restored 226 passes with one optional skip. The 3.14.10 admission,
aggregation, set, VM/math and affine suites passed 79/79.

### Algebraic frontier — qualified quadratic reduction

[Proof, measurements, source fixture, raw results and reproduction](../../docs/research/ALGEBRAIC_COMPLEXITY_FRONTIER.md#qualification).
Seven interleaved blocks per interpreter, candidate 1d7744a against e61cf9a.
Complete-process median paired speedups were 11.20× vs main and 17.99× vs
stock on 3.12.14, and 11.90× vs main and 19.67× vs stock on 3.14.10.
Each cohort recorded 756/756 eligible warm moment hits plus 378/378 on
the existing product plan. Tiny controls stayed in Python, with a 0.23 µs
median penalty vs stock for the 3.12 squared-error generator. All result
digests agreed. Local 3.12 suite passed 227 with one optional eth_utils
skip, then all five Ethereum tests passed in the locked Ape environment.
The focused 3.14 suite passed 80 tests. Both include the 64 generated
polynomial differentials. No extrapolation to application portfolios.

### Algebraic frontier 4 — Partition quadratic moments at integer crossings

Test whether three inclusive pieces can share one sorted prefix table. On 3.12.14 the five focused suites passed 90 tests including nine partition forms, i64 endpoints and child builtin invalidation. Differential failures exposed a reversed minimum selection, fixed before committing. Only affine differences in v-q can split a piece. Single-sided filtered squares exercise range restriction. Independent two-bound windows still use the existing sums and counts. Speed and exposure gates remain open.

### Algebraic frontier 5 — Project weighted and two-coordinate reductions

Test whether weighted mass, first and second moments and two independent projections can replace the inner loop. All 94 focused tests pass on CPython 3.12.14, including first-call hits for truncated zip, weighted absolute errors, two-coordinate squared norms and dot products. The private capsule moved to v2 to carry an optional weight column. Coefficients above 2^22 in weighted terms decline. Arbitrary dimension, weight placement and cross-coordinate products remain open.

### Algebraic frontier 6 — Count ordered ranks and project closed intervals

The sorted index supports strict inversions via prefix multiplicity, unordered absolute differences via rank coefficients and closed interval probes via two endpoint sums. CPython 3.12.14 passed 98 focused tests including ties, signed overlap weights, touching endpoints and reversed intervals falling back. Ordered all-pairs sums use the existing two-domain scalar shape. General multidimensional dominance and alternate index-loop spellings remain deferred.

### Algebraic frontier 7 — Aggregate duplicate joins and count existence predicates

Group exact keys once and project the requested polynomial at each probe. Semi and anti counts preserve probe multiplicity. Homogeneous integer, byte and Unicode keys passed. Initial matrix failed 29 tests each on CPython 3.13 and 3.15 because GET_ITER multiplicity varied. Propose domain order from argument loads and keep full witness equality. After repair, focused passes on 3.11 through 3.15 were 65, 107, 106, 107, 106 respectively. Skips were 42, 0, 1, 0, 1. Short-circuit skew remains a profitability risk for membership.

### Algebraic frontier 8 — Lower bounded moment IR through the existing batch bridge

The bytecode interpreter produces one IR descriptor carrying partitions, weight and grouping roles, and independent coordinate projections. Derive required moment orders from nonzero columns and select the cheaper product/add plans after cancellation. Offline SymPy expansion verified weighted partition additivity and rank coefficients. Focused suite passes across 3.11–3.15 were 65, 108, 107, 108 and 107. No additional runtime dependency.

### Algebraic frontier 9 — Check executed upstream workloads for algebraic exposure

Executed ten upstream workloads in 63 timed fresh processes and separate stock profiles. Canonical outputs agreed. Recovered an omitted target-directory RDFLib profile by correcting the file filter. Zero candidate aggregation attachments, so all new plans remain branch-only research. Ape process median was 2.278 seconds versus 2.224 stock and 2.167 base. Full results and limitations in the frontier report.

### Algebraic frontier 10 — Qualify bounded algebraic plans and compact plain snapshots

Seven randomized process blocks verified unchanged functions against stock, 5a7cc1e and independent manual Python and Zig. Full synthetic panels reached 19.3–24.0× on 3.12–3.15. The two-loop 3.11 panel reached 7.9×. No qualifying native-hit misses. The separate final recheck also matched all outputs. Initial warm squared error lost 5–7%, recovered to within 1% by omitting unused columns. Cold overhead, small declines, short-circuit membership regressions and zero application exposure preclude production recommendation. Twelve-suite passes totaled 703 across five versions with pinned Zig. A no-Zig float signed-zero failure also occurs on the baseline. See docs/research/ALGEBRAIC_COMPLEXITY_FRONTIER.md for hypotheses, exactness, limits, raw evidence and reproduction.

### Semantic lifting 8 — Restore signed zero and quotient rounding in the compiler-free VM

Base ed85fb7 returned +0.0 for -0.0 // 3.0 in tier3-vm. Adding opposite signed zeros erased the sign. Return copysign directly on zero and use CPython's near-integral quotient correction, matching the generated backend. On 3.11–3.15 both focused tests passed, including 100 VM quotient hits per interpreter with Zig discovery disabled, subnormals, infinities, NaNs, signed-zero exceptions, comparison, conversion and boxing. No new kernel.

### Semantic lifting 1 — Attribute executed workload and algebraic frames

Joined the 957 ranked observations at 6386f77 to their recorded rejection categories and mapped all 4,597 algebraic profile observations back to CPython 3.12 bytecode by location and qualified name. The broad reduction screen flagged 301 for review. Classification is a single triage hypothesis per observation, not dynamic proof or additive CPU attribution. No numeric width is inferred from an opcode. Dynamic dispatch, mutation and binding objects dominate the observed boundaries. See benchmarks/competitive/lifting/attribute.py and results/lifting/attribution.jsonl.gz.

### Semantic lifting 2 — Execute targeted public workloads before lifting

Used TheAlgorithms/Python at 9059f70e80e3be3c987b9e7c20d63f5053b0d440 and joelgrus/data-science-from-scratch at d5d0f117f41b3ccab3b07f1ee1fa21cfcf69afa1 plus pinned public wheels. Ran 16 diagnostic cases covering 12 requested areas including local Ethereum signing and ABI event-data processing. The hottest Python frames for spatial clustering, dot products, a DEAP objective and SymPy multiplicity counting were generator bodies. These motivate lifting scalar moments with terminal projection. Initial wheel-only resolution failed for ta, pyinter and simpleai, ranky lacked tqdm and pyfinance lacked statsmodels. Used actual pandas, IntervalTree, SciPy and Empyrical APIs as separate cases. No source edits upstream.

### Semantic lifting 3–4a — Lift single integer moments, constant fields and local zip reductions

Reuse the existing projected sum with a single zero query. Verified bytecode preserves unpack slots, terminal one-tuples, Python power, builtin watches, length assertions and zip truncation. Snapshot checks only exact storage and checked i64 differences. Three new tests passed on each of 3.12–3.15 plus the existing math suites on all five versions. The first test run exposed 3.13 discarded unpack stores and pytest assertion rewriting, now tested with original assertion bytecode. Preliminary actual native hits include the unchanged DEAP sphere, SymPy multiplicity counter and dot and distance functions. No application claim yet.

### Semantic lifting 4b — Normalize restartable domains before existing moment execution

Reuse range substitution on exact range inputs, enumerated index weights, native contiguous q/B memoryviews backed by immutable bytes, and CPython 3.12 exact keys and values views with verified dictionaries. Never inspect caller-owned iterator state. CPython 3.12 at 16,384 elements including preparation measured squared sums in 171/646 µs for values, 175/653 for keys and 19/773 for contiguous signed words (candidate/stock). The synthetic 2,048 by 128 dictionary batch measured 45 µs versus 18.1 ms. Four domain tests passed per 3.12–3.15. Other view ABIs, arbitrary descriptors and mutable buffer exporters remain declined.

### Semantic lifting 5 — Bound wide transfer reductions and measure preparation

Reconstructed square sums with existing Zig signed 64-bit moment and weighted bridges on signed base-2^62 columns. Python bigint parity on nine 1,024-row cases including ABI-decoded local transfer amounts, signed/unsigned 128 and 256, unsigned 512 and signed 769. The direct path hit only on the 60-bit amounts. The conservative signed bound for u256 totals is 523 bits. Python column preparation alone exceeded stock in every median, so defer wide input admission. No cryptographic change.

### Semantic lifting 6 — Replay graph intersections and grouped bindings with admission diagnostics

Reused pinned NetworkX graph and RDFLib SPARQL factories. Output parity, no aggregation or set plans. NetworkX executed 7,680 Set.__and__ calls over custom AtlasView keys, with structural rejection. RDFLib executed 1,600 Aggregator.update calls on unsupported bindings. Neither can be replaced by a prepared builtin set or direct field snapshot without losing mapping iteration, callbacks or observable group updates. Defer both. Profiling and admission ran separately.

### Semantic lifting 7 — Defer symbolic imports and bound membership work

The compiler witness now checks common binary and squared-difference expressions without importing the expanded moment stack. Skip generator creation probes outside diagnostics and decline attached tiny batches directly. Sample at most 64 probes against four leading rows via exact integers or pointer identity. Four probes alone missed a skewed negative control. Seven-block first squared-error medians fell 2.38→1.37 ms on 3.12 and 2.24→1.52 ms on 3.14. Declined 4×3 generators fell 1242→1148 and 1242→1121 ns respectively. Empty calls and early anti-membership still have overhead. 17/17 applicable native cases per 3.12–3.15, 2/2 on 3.11. No extra user comparison callbacks. Controls label the ed85fb7 checkout main by harness convention and record the precommit HEAD. The candidate includes this checkpoint’s working tree.

### Semantic lifting 9 — Measure upstream exposure and application boundaries

Seven fresh-process blocks on 3.12.14 matched all eight result digests across stock, ed85fb7 and candidate. TheAlgorithms integer DBSCAN at 60 by 768 took 703→212 ms including startup and three clusterings, with 14,400 attributable distance hits per process. Warm dot and DEAP sphere accelerated 2.38× and 3.13× on exact integer lists. Replicated SymPy rows were only a stress test. Ordinary root lists, DEAP evolution with list subclasses, small DBSCAN and float DBSCAN had zero hits. First-call costs and process regressions preclude general rollout. DEAP evolution initially lacked moocore, resolved with isolated benchmark-only packages. Added named tuple, property, tracing, wide range and local monitoring checks. A one-line generator emits no stock LINE event on 3.13–3.15, so require every PY_RESUME event on all supported versions.

### Semantic lifting 1b — Honor recorded execution and cost decisions during profile triage

The saved workload status calls success native_execution. Prefer that status and explicit cost decisions to coarse opcode hypotheses. Regenerated 5,554 observations with three existing native controls, two unprofitable and eight below threshold. All 4,597 algebraic source matches and 301 review flags retained.

### Semantic lifting 10a — Audit native execution and replay application controls

All 5,880 eligible large-call hits across 3.11–3.15 with matching manual, Zig and stock results. 744 targeted passes and no failures. Includes seeded threshold and width tests and callback and KeyError ordering. Reused the 42-definition pyperformance panel with 1,176 fresh workers and 98 Ape lifecycle runs. Stock divided by precompiled process geomeans were 0.951× and 0.948× on 3.12 and 3.14 and 0.990× on Ape. Preserve the sandboxed Foundry timeout separately. The indexed fixture required its original Matplotlib 3.10.8 dataset. The first staged moment control lacked bitset_reference, so the successful replay used the original script in place. Raw measurements and a standalone integrity audit accompany the replay driver.

### Semantic lifting 10b — Document semantic lifting decisions and reproducibility

Published the upstream, negative, mathematical and independent results separately. Verified links, shell syntax and the saved results with the standard-library audit. Three upstream functions show attributable warm gains, while integer DBSCAN alone establishes a clear enclosing workload win. Keep expanded recognition experimental. Recommend the independent VM fix, separate review of low-cost admission changes, and further work on dispatch and dynamic operations. See docs/research/SEMANTIC_LIFTING_FRONTIER.md.

### Fused JSON 0 — Establish the published and mathematical baselines on main

Start from 0140cfb. The VM repair is byte-identical and the generator constant-pool fix is shared at e3020d5. Restored the research math tree and evidence from d17294f, verified no src, native or tests difference to that checkpoint. PyPI had no epona package. Used the SHA-verified dev29 GitHub prerelease independently from the built semantic checkout. Seven blocks each on 11 existing JSON fixtures passed digest parity. Recorded stock phase samples and 98 passing JSON, schema, math and VM tests on CPython 3.12.14. The local lock has Django 5.2.10. No historical timing was substituted.

### Fused JSON 1 — Pin simdjson 5.4.1 and compare parser candidates

The 126 parser selection workers succeeded. Median parser-only Twitter, CITM and Canada costs were 171/433/2052 µs in upstream simdjson, 229/625/2829 in zimdjson and 2766/5380/17887 in Zig std. The C++ runtime chose icelake. simdjson-zig requires Zig 0.17.1 and failed on 0.14.1. Fully materialized fastsimdjson was fastest among the Python alternatives here. Adopt the unmodified upstream amalgamation under MIT with notices and keep Python construction and projection inside batched operations.

### Fused JSON 2 — Encapsulate SIMD parsing in the versioned hook

Statically compile the C++17 parser object into the existing CPython hook. A GIL-held C ABI runs one complete batch within an exclusive thread-local tape lease. Reentry declines, reuse is limited to 2 MiB inputs, larger inputs through 8 MiB use a temporary parser. Nulls, invalid Unicode, trailing input, reuse after rejection and four caller threads exercised on Linux 3.12. The core retains its abi3 interface. Other wheel targets require verification.

### Fused JSON 3 — Guard the default Tier 1 scanner and materialize exact Python values

Opt-in EPONA_SIMD_JSON=decode leaves standard loads, hooks, bytes decoding and diagnostics with CPython. Restricted to default exact scanner settings, offset zero, at least 2048 characters and bounded containers. Memoized keys are local to one document. Restores only the owned scanner and yields to the decimal experiment. The 3.12 pilot recorded ten native calls each and 2.28× Twitter, 3.37× Canada and 2.42× CITM CPU gains. Four tests passed per version including 240 generated documents and corruptions, unsupported numbers, encoding, nesting, callbacks and ownership. Competitive costs measured separately.

### Fused JSON 4 — Feed required Tier 2 fields to existing Zig aggregations

A private provider consumes NODE_LIST, STRUCT and leaf paths in the schema arena. One validated DOM feeds bounded native i64 columns, Boolean selection and grouped query IDs with duplicate and order preservation. The existing operation 8/14 Zig bridge owns reduction and boxing. Five tests pass on 3.12 including escaped duplicate names, ignored malformed subtrees and missing or out-of-range fields. Seven nested-column batches each verified ten native hits per path. Floating-point and arbitrary validator execution remain outside the proof.

### Fused JSON 5 — Prove complete loads regions and share the polynomial lowering

Executed upstream discovery first. Most callers return or retain the parsed graph. Bound the research rewrite to the unchanged diagnostic functions. Reuse reduction extraction, the constant field projector, compiled witness, MomentIR and the existing Zig projection provider. Account for CPython module import NULL placement and 3.15 constant ordering. All five requested shapes recorded first-call hits on 3.12–3.15. Seven focused tests per version cover escaping graphs, callback counts, predicate short circuit, late key errors, decoder mutation, builtin shadowing and parser-first error ordering. Activation is opt-in through EPONA_SIMD_JSON=1.

### Fused JSON 6 — Accumulate exact moments during bounded JSON traversal

Use the v4 private snapshot bridge to feed 512-value tiles to Zig, reusing sumI64Wide and Projection.from. For 65,536 full-width integers and 128 probes, median time fell from 2.55 to 2.42 ms and the value column shrank from 512 KiB to 4 KiB. Inputs 511, 512, 513, 4096 and 65536 verified 700 native hits, including signed extremes. 69 projection and aggregation tests passed. The DOM and outputs still occupy space. Grouped keys retain contiguous columns. No evidence justified additional expression families.

### Fused JSON 7 — Share document limits and avoid cold schema imports

Apply the same 2,048 character or byte threshold and 8 MiB upper bound to cold admission and attached execution. Eligible complete sums use the existing Tier 3 guard order, with the default scanner available on replay. Bound the query count at 4096. Lazy Tier 2 imports reduced a fresh-process distance probe from 14.46 to 7.70 ms, with five hits each. Small and unsupported cases still pay dispatch overhead. Rechecked 73 JSON and math tests on each 3.12–3.15 and 30 applicable on 3.11. Missing jsonschema in three lean cohorts was resolved through separate test-only directories, then all seven schema tests passed per cohort.

### Fused JSON 8 — Separate upstream decoding gains from pre-existing acceleration

Preserved stock profiles and paired process runs for 15 cases including real upstream functions and three constructed combinations. After fixing a profile module shadowing issue, replaced both entire DSPy and SGLang series with seven new blocks and kept the originals. Eight on/off pairs isolate the scanner. Web3 1.59×, SGLang 1.63× and Ape config 1.80× warm against off. DSPy 0.995× and DBSCAN 1.07× do not substantiate large JSON benefits. No upstream native projection hits. vLLM import failed without torch. No inference or whole-application claim.

### Fused JSON 9 — Pair competitive samples and verify allocation attribution

294 decoding and 455 mathematical fresh processes, seven blocks per pair, identical result digests. Candidate 1.95–2.93× stock large-document throughput and 0.50–0.64× fastsimdjson, tiny 0.925× stock. Fused 3.59–188× fastsimdjson plus Python warm with all 350 projected calls across 3.12 and 3.14. Only grouped and distance cases improved reliably end to end. Memray disabled projection, so measured object-domain allocator requests independently without tracing. 28–155 requests with one verified projection versus 42,663–1,053,991 on stock. Standalone reference processes verified all 128 distance outputs, with build contention affecting those timings.

### Fused JSON 10a — Repair projection handle lifetime and requalify fused execution

ASan caught stack-use-after-scope in the range-for over a temporary simdjson_result. Copy the DOM object handle for the loop lifetime. Guard changes to whitespace, encoding and scanner bindings. The instrumented C++ parser, bridge and C hook passed 11 tests after repair, including additional mutation fuzzing, threads, reinstall, tracing and monitoring. The 455 fresh processes and projection controls were repeated. Use unprefixed results instead of pilot-* for projection. All 350 eligible hits verified, 3.38–155.73× fastsimdjson plus Python warm, 4.87× stock distance process. Allocation probe now records 43–170 requests. Tiling saves column storage with essentially neutral time at 65,536 rows. Opt-in panel 77 passes per 3.12–3.15, 32 applicable on 3.11.

### Partial native execution baseline

[Research notes](../../docs/research/PARTIAL_NATIVE_EXECUTION.md) record
the tree comparison against 43acca0 and the 100-test baseline. Restored
three missing moments archives from d17294f without changing runtime code.

### Partial admission census on b84fe90

[156 frame rows](../competitive/results/partial/census.json.gz) across eight
CPU workloads isolate one large arithmetic prefix in a region-N density
sweep. Zero Tier 3 hits. See the [boundary review](../../docs/research/PARTIAL_NATIVE_EXECUTION.md)
for policy versus operation-level exclusions.

### Empty-stack continuation pilot

GIL CPython 3.12.14, compiler-free. [First timing and failed setup attempts](../competitive/results/partial/pilots.txt.gz)
include the initial uncoalesced experiment at approximate parity. Recoloring
unique SSA ids removed 150 slot operations. The [pre-gate worker block](../competitive/results/partial/initial.jsonl.gz)
recorded 240,000 transitions for 240,000 water calls and matched digests.
The [size sweep](../competitive/results/partial/size.jsonl.gz) guided the
conservative admission check. Initial C ASan/UBSan run passed 57 focused
tests. Twelve partial tests passed after adding monitoring and application
coverage. These pilots precede final qualification.

### Partial execution under changing types and unsupported calls

[2980cdd paired workers](../competitive/results/partial/final.jsonl.gz)
found 1.272× warm and 1.168× process against stock on water. The
[mpmath profile](../competitive/results/partial/mp-profile.json.gz)
confirms the whole lifter rejects the library's alternate exp binding.
[Paired backend runs](../competitive/results/partial/mp.jsonl.gz)
include a loss to stock with default interception. The
[miss panel](../competitive/results/partial/misses.jsonl.gz) exposed
60,000 replays on 60,000 late zero divisors. Unhook after 16 consecutive
data misses. The [extended controls](../competitive/results/partial/controls.jsonl.gz)
show 0.994× unsupported and 0.970× complete warm relative to b84fe90.
Fourteen targeted tests pass. Keep the flag off by default.

### Partial execution checkpoint on 354c10f

[Research report](../../docs/research/PARTIAL_NATIVE_EXECUTION.md) and
[raw captures](../competitive/results/partial/) include 306 passing tests,
64 focused C ASan/UBSan passes and the other four minor-version smokes.
Seven application blocks after miss backoff gave 1.210× stock warm and
1.126× process. With mpmath frames excluded in every Epona arm, 15
longer blocks gave 1.078× stock warm on the upstream dynamic call.
Process improvement remains uncertain. The default mpmath configuration
lost to stock. The complete-region control still needs qualification.
Keep partial execution opt-in on the 3.12 compiler-free path.

### Merged main — competitive runtime and Ape score

Tested 288b7bc on five randomized fresh-process blocks. Hypothesis — compiler-free acceleration of hot helpers can pay for interception in complete jobs. The eight-worker Python score was 119.2 warm and 108.0 process on stock 100, versus 104.6 and 47.7 for CinderX and 469.3 and 109.1 for PyPy. Only spectral norm and Django recorded native hits (31,198 Tier 3 and 120,000 Tier 1). Output digests matched. The other six scored 98.3 warm.

Ape calldata gained 17.78× with 260 Tier 1 calls. The portfolio workflows scored 94.6 overall despite matching all 30 states, receipts and trace checks. CinderX scored 49.9. PyPy failed to build msgspec. The 3.14 library panel excluded both Coincurve cases with errors preserved. WETH fork reads matched on all three available engines. Prioritize trace and startup costs. See the [report](../../docs/research/MERGED_RUNTIME_SCORE.md) and [raw measurements](../competitive/results/merged-score/).

A separate exact integer convolution experiment tested whether a native NTT repays setup against a direct C loop. Five inputs per size matched at every coefficient. It lost at 2,048, reached 1.21× at 4,096 and 6.51× at 32,768. The tester CPU profile exposed no corresponding transform workload. Retain the benchmark only. The sanitizer harness passed after rerunning outside the ptrace sandbox.

### Campaign A — Exact convolution and Zig NTT frontier (`research/ntt-frontier`)

Branched from `2e8b00c`. Ported `ntt_control.c` to Zig (`native/ntt.zig`) with six primes $< 2^{30}$ (supporting $N \le 2^{23}$, cumulative modulus 177 bits covering all `i64` inputs in `i256`), DIF/DIT zero-bit-reversal cached twiddles, Barrett, Montgomery, Shoup radix-2/4, and `@Vector(4, u32)` SIMD butterflies, Garner multi-prime CRT, compact-pair sparse Direct, Karatsuba, pure-Zig Kronecker, Overlap-Add NTT, and adaptive selection.

- **Variant ablation ($n=32,768$, 1-prime)**: C `ntt_control.c` `18.43 ms` -> Zig scalar `% P` `9.42 ms` -> Barrett R2 `6.81 ms` -> Montgomery R2 `2.97 ms` -> Shoup R4 SIMD (`-mcpu=baseline`) `3.07 ms` (**6.01×**) and `-mcpu=native` AVX2 `2.58 ms` (**7.14×**). Crossover vs direct drops from `4,096` to `256`.
- **Native libraries (portable `-mcpu=baseline`)**: At $n=16,384$, Zig NTT ran `1.38 ms` (u7) / `2.83 ms` (i16 2-prime) / `5.47 ms` (i32 3-prime) vs FLINT `fmpz_poly` `2.57` / `5.20` / `10.26 ms` (**1.84×–1.88× faster**) and native C-GMP Kronecker `4.12` / `6.25 ms` (**2.21×–2.98× faster**). Compact-pair sparse direct reached `189.5 µs` on 1%-sparse `16,384` (19.4× faster than FLINT). Overlap-Add cut skewed `256×32,768` from `3.28 ms` to `1.98 ms` (1.66×).
- **Tier 3 integration & complete-process qualification (5 fresh-process blocks, CPython 3.14)**: Extended existing Tier 3 bytecode-witness recognition (`src/epona/tier3/convolution.py`) + Limited-API direct C-ABI capsule (`core.make_convolve_kernel`). Unchanged pure-Python `poly_mul` ($n=2,048$): warm `400.80 -> 0.52 ms` (**770.8×**), complete process `1,270.05 -> 102.30 ms` (**12.41×** vs stock, **2.56×** vs PyPy, **1.29×** vs explicit FLINT process; 3/3 hits). Unchanged `correlate_full` ($n=2,048$): process `1,621.24 -> 100.42 ms` (**16.14×**, 3/3 hits). Unchanged upstream `sympy.discrete.convolutions.convolution_int` ($n=4,096$): warm `29.43 -> 1.02 ms` (**28.7×**), complete process `660.75 -> 595.21 ms` (**1.11×**, and **1.19×** on 32-bit signed 3-prime CRT, 3/3 hits).
- **Negative controls & regressions**: Short SymPy `convolution_int` ($n=1,024$, 5 calls) improved 19.4× warm (`4.00 -> 0.21 ms`) but lost complete process (`616.16` vs `579.90 ms`, `0.94×`) due to SymPy import + install cost. Declined tiny/float/bigint controls recorded 0 hits and warm parity (`+1.48 ms` one-time probe on float; `+10–14 ms` process startup). Verification: Zig Debug & `ReleaseSafe` unit tests, `core_simd.zig`, and pytest passed on 3.12 (and `test_convolution.py` on 3.14). See [NTT_FRONTIER.md](../../docs/research/NTT_FRONTIER.md) and [`results/ntt-frontier/`](../competitive/results/ntt-frontier/).

### Campaign B — Adaptive execution coverage frontier (`research/adaptive-execution-coverage` from `2e8b00c`)

Measured on Linux x86_64 pinned to CPU 1 in 5 randomized fresh-process blocks (3 for full Ape plugin discovery), comparing stock CPython 3.14/3.12, baseline Epona (`2e8b00c`), candidate Epona (`10aba48`), CinderX (`2026.11.23.0`), and PyPy (`3.11.17`). See the [report](../../docs/research/ADAPTIVE_EXECUTION_COVERAGE.md) and [raw measurements](../competitive/results/adaptive-coverage/).

- **Exclusive-CPU attribution of the 6 zero-hit pyperformance workloads:** `richards`, `deltablue`, and `float` spend 70–90% exclusive CPU in OOP attribute/method dispatch (`LOAD_ATTR`/`STORE_ATTR`, max scalar prefix 2–8 ops, 0 hooked functions); `nqueens` is 94.7% generators (`CO_GENERATOR`, 0 hooked); `json_loads` is 71.7% stdlib `_json`/`re` on <750 B payloads (0 hooked); only `nbody` (`advance`, 65.5% CPU) suffered persistent zero-hit hooking (4 funcs, `ADMISSION_CALL_SHAPE`). Added O(1) `func_watch_callback` pre-filter, 16-miss call-shape backoff, and zero-padding `SpecState.rej_sig_hits` 64-miss rejected-signature backoff. Steady-state workload time across all 6 zero-hit workloads stayed within `0.97×–1.01×` of stock CPython 3.14 (`spectral_norm` 1.87× process / 15,598 T3 hits; `django_template` 1.11× process / 100,000 T1 hits).
- **Ape profiling & recursive nested EVM ABI (`native/eth_kernels.zig`):** Uncontended Ape plugin discovery (`ecosystem_names`) added +3.77% (2,506 -> 2,601 ms; dominated by `builtins.compile` 12.6% and `py_ecc` 9.8%). `evm_trace` conversion spent 58.4% exclusive CPU in `Enum.__eq__`/`__get__`/`getattr`, with candidate Epona cutting workload overhead from +11.1 ms to +2.1 ms. Adding stack-allocated recursive `AbiArena` accelerated nested `["(uint256,uint256[])[]"]` from 932.01 ms stock / 938.88 ms baseline (0 hits) to **5.19 ms warm (179.6×)** and **460.0 vs 1,378.1 ms complete-process (3.00×)** with 128/128 verified Tier 1 hits, while preserving all flat codecs (`eth_abi_flat` 66.7× warm, `eth_rlp` 26.8×, `eth_checksum_keccak` 34.1×, zero regression).
- **Tree reductions, relational group-by, and fused materialization (`native/scan_relational.zig`, `src/epona/tier3/scan_relational.py`):** Complexity-reducing `range_sums` ($O(n+m)$) achieved **28.39× process / 518.5× workload** (3,741 -> 131.8 ms, vs PyPy 1,103.5 ms, CinderX 3,727.4 ms, 3/3 hits); segment-tree `range_mins` ($O(n+m\log n)$) achieved **22.51× process / 429.3× workload** (2,939 -> 130.6 ms, vs PyPy 552.8 ms, 3/3 hits); insertion-ordered `groupby_sum` achieved **1.54× workload** (178.5 vs 179.3 ms stock / 191.3 ms baseline, 8/8 hits); `fused_zip_affine` achieved **1.76× workload / 1.11× process** (183.3 vs 203.3 ms stock, 10/10 hits). **Negative / boundary findings:** single-pass `O(n)` list-boxing `prefix_max` lost (`0.69×` workload) because stock Python reuses existing `PyLongObject*` pointers via `Py_INCREF` while Limited-API `PyLong_FromLongLong` allocates 50k new ints; `prefix_sum` (1.14× work / 0.96× proc) and `fused_filter_map` (1.10× work / 0.94× proc) did not repay process startup on 30 ms jobs.
- **Partial-region execution (`partial_312.h`, CPython 3.12):** Recovered **0 transitions / 0.0% exclusive CPU** across all 6 zero-hit pyperformance workloads and Ape; on synthetic 96–512 op straight-line float prefixes, VM + frame-resume handoff yielded `0.34×–0.61×` vs stock 3.12 (1,024 ops hit the code-size cap). Keep `enable_partial_execution=False` by default.
- **Tests:** 114 passed on CPython 3.12 + 29 passed on CPython 3.14 (`test_adaptive_coverage.py` and core regression/safety suites), 0 failures, all SHA-256 digests matched.


## Generalized execution coverage from `bf30e41`

The dev31 tag and main resolve to the same source. The [38-case stock census](../competitive/coverage/baseline.json.gz) precedes runtime changes. It contains every cProfile entry, exact admission events from a separate late install, observed argument shapes and overlapping opcode/representation heatmaps. Across one profiled invocation per case (including controls, Ethereum normalized over 40 calls), unsupported arguments account for 718 ms of exclusive process CPU and attribute/method restrictions a further 293 ms. Instrumentation especially inflates call-heavy code. Use the independent fresh-process runs for speed, never these profile durations. Richards, dataclass serialization and CSV are large uncovered costs. The first experiment tests whether bounded, effect-free reads can amortize guards across an entire loop.

### Guarded record loops

The experimental CPython 3.12 adapter projects only referenced fields from ordinary instances, slots, Unicode-key dictionaries and exact tuples into bounded Zig registers. In [five randomized fresh-process pilot blocks](../competitive/coverage/record-pilot.jsonl.gz), median paired stock/candidate-on warm ratios for invoice, payroll, stocktake, shipping and centroid were 3.398, 2.499, 1.920, 2.003 and 1.978. Process ratios were 1.133, 0.965, 0.951, 0.972 and 1.013 respectively. These are the five targeted loops, not the portfolio aggregate. All 125 workers agreed within case. A shared-key shadow guard replaced per-row method-name scanning after the first invoice probe. The focused lookup/loop suite passed 19 tests including mutation, exception and identity controls. Keep off by default.

### Ordered statistics and exits

The same opt-in loop path now supports scalar float streams, guarded builtin `sum` and `len` inputs, optional dictionary fields tested by identity, multiple continue edges and an early return of the final accumulator. Exact float validation precedes CPython's own compensated sum. Forward jumps remain bounded by the loop body. [Independent differential run](../competitive/coverage/differential.json) over 960 variance, weighted-mean, integration and recurrence inputs found no bytewise float or exception-argument differences, including 59 exceptions. The four functions recorded 783 hits and 173 guard failures. All 14 loop tests passed.

### Regression isolation

The unchanged main JSON file failed two tests on this host. Restoring an inherited decoder method with `setattr` had created an instance override. Patching the instance dictionary restores its exact state and an extra assertion now checks this. The record fixtures also isolate Hypothesis's GC timing callback and separately verify replay with a registered callback. The combined JSON and loop run passed 31 tests. The GCC AddressSanitizer and UndefinedBehaviorSanitizer hook run passed 52 focused tests before adding the explicit callback test.

### Access to existing convolution kernels

The opt-in normalization experiment accepts the existing exact integer enumeration domain with a bounded symbolic update. It checks both loop exits, the returned object and the index, product and old-value operands. Temporary names, exchanged operands and expanded assignment can use the same guarded Zig capsule. All ten convolution tests passed, including the new wrong-index negative, dynamic rebinding and float fallback tests. These positive controls are separate from independent coverage.

### Polymorphic object reads

Direct field loops can now prove up to three additional layouts per invocation. The additional receiver pointers never outlive the GIL-protected input sequence. A weak primary receiver and a version guard cover the repeated layout. Method inlining remains monomorphic. The 25 focused object tests passed, including mixed dictionary-backed and slotted instances, collection of a former receiver class, and recovery after 150 descriptor-heavy calls. The 960-case differential results remained unchanged.

### Phase 1 recovery and qualification (from `403fd70`, CPython 3.12.16)

Rebuilt `_epona_core` and `_epona_hook` with `native/build_native.py` and `ziglang==0.14.1` on Linux x86_64 (Intel Xeon @ 2.30 GHz, CPython 3.12.16). Verified the 960-case differential oracle bit-exact (`sha256: 4195d1ff16d7c78beb5054702e67ffbc38403a6e7c07a295acbb092895b75905`, 59 exceptions, 0 mismatches), full pytest suite (`358 passed, 3 skipped, 0 failed`), ASan+UBSan (`eval_hook.c`, `module_core.c`, `json_bridge.cpp`: `74 passed, 1 skipped, 0 errors`), and Zig `ReleaseSafe` unit tests (`record_loop.zig`, `core_simd.zig`). Resolved Polars non-deterministic float-mean ordering (~4.97e-14 ULP variance even with `POLARS_MAX_THREADS=1` and `maintain_order=True`) via deterministic semantic parity validation against `math.fsum` (`<= 1e-12` per bucket, `<= 1e-11` cross-runtime) while preserving exact bitwise digests for all other 37 workloads. Completed the missing 3-block benchmark archive (`benchmarks/competitive/coverage/repeat.jsonl.gz`, 570 workers on CPU 1 comparing `stock`, `v0.1.0.dev31` wheel, `main` `bf30e41`, `off`, and `on`): 0 parity differences across all 38 cases × 5 modes, 9/28 (32.1%) independent native-hit coverage, `1.2924×` independent warm geomean, `0.9685×` independent process geomean, and `0.9981×` steady-state on the 19 zero-hit independent cases (`paired.csv` regenerated).


### Object VM recovery from `48ab566`

Linux x86-64, CPython 3.12.16, Zig 0.14.1, canonical native build. Initial full suite 383 passed, 2 skipped, 3 failures. Pytest plugin autoload raised the recursion limit to 100000 even on `c870074`, `2da0822`, and `d0dc945`. At the stock limit the recursion test passes. Both remaining failures came from the staged startup tests (json preloads collections and functools, and flags were sampled after uninstall). Checking the actual hook exposed a leak on explicit Tier 3 access before compilation. The pipeline now adopts the installed hook and reinstalls on reuse. With PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 the suite passed 387 tests. Both optional upstream tests separately passed with chemicals 1.5.2. Freeze the independent holdout in coverage/holdout.py before measuring it. No default changes.

### Frozen portfolio and Object VM profiling before admission changes

The 798 fresh workers in `competitive/coverage/checkpoints.jsonl.gz` agreed across 38 cases × 7 modes × 3 blocks. The independent 28 staged cases reached 1.8105× warm and 1.0227× process vs 1.2416× and 0.9349× for the concurrent c870074 rerun. Dedicated 20/50-call trials in staged-objects.jsonl.gz show 0.886× Richards, 0.738× service, 0.406× mutation and 2.012× float. These are combined configurations. VM-only SIGPROF samples (staged-profile.jsonl) found 1042/1102 Richards PCs inside the hook, despite zero slow comparisons and binary operations. Mutation spent 99/1002 samples on one Py_DECREF site. Test bounded per-input paired admission instead of dropping the function permanently on arithmetic counts.

### Input-sensitive VM trial and identity guards

Four cost slots per plan, separate from correctness guards, use the existing signature hash plus type versions, length bucket and first element type. Compare two pairs of real calls with a 5% margin and retry after 256 declined or 1024 accepted calls. Counter ranges are bounded by construction. Preserve boxed input identity and rich comparison results, delegate integer true division and mixed comparisons, avoid signed shift UB, and decline nested closure plans. The focused suite passed 19 tests including 2000 deterministic differential calls. Raw pilot `competitive/coverage/admission-pilot.jsonl.gz` has 108 matched workers. VM-only warm ratios included 1.51× float and 2.10× small methods but 0.77× Richards and 0.79× service. A Python comparison call can still encounter intercepted callees. Keep Object VM disabled by default.

### Import ownership and guarded library installation

Remove duplicate stdlib registration from the full registry. Use a single owner for rollback, reentrant removal and restoration. Protect private stdlib entry points with implementation fingerprints, restrict NetworkX link prediction to tested releases and isolate the four research hooks behind enable_library_pipelines. The new CSV continuation handles changes and uninstall after a row read without rewinding the iterator. The startup and pipeline suites passed 17 tests. NetworkX 3.4.2 passed all 3 API tests. The CPython 3.12.16 stamped test wheel passed compiler-free native verification and 47 focused tests. Full ablations and compatibility checks follow.

### Independent ablations, holdout and follow-up repairs

On `e1de4f7`, 1254 frozen measurements (11 modes × 38 × 3) agreed. Independent all-on warm/process 1.7156×/0.9777× vs 1.8046×/1.0672× without the Object VM. All 300 holdout workers agreed. These measurements precede the callback fixes. The accompanying startup archive has seven randomized blocks including explicit tier access. Raw rows, derived paired CSVs, and qualification_report.py are in competitive/coverage.

A new deepcopy test exposed stale dataclass field snapshots (1 instead of 9). The repair pins names and only snapshots the leading atomic fields. Later fields are fetched in order and delegated to the interpreter's recursive helper. Native graph validation now declines custom hash keys before probing. The 3.11 test environment selected NetworkX 3.6.1, which initially fell back. Confirmed 4 API tests with this version and included it in the supported set. Early sanitizer runs reproduced the dataclass failure and exposed timing-dependent admission and a missing plan budget. Added a saturating per-thread 16-miss signal to the paired decision, accounted successful nested hits only, saturated cold counters and shared the cold compile/time budgets. Explicit recursion test limits isolate py_ecc's process-wide limit of 100000. The focused native suite passed 35 tests. One concurrent full-suite run exceeded the JIT time budget (399 passed, 1 failure), to be rechecked in isolation.

### Final qualification of 12844c5

All 570 frozen, 108 object and 270 holdout timings and 162 diagnostic workers matched their references. Independent all-on 21/28 hits, 1.7180× warm, 0.9936× process, 0.9639× on seven misses. Off 3/28, 1.0889×, 0.9471×, 0.9753×. The holdout favored omitting the VM (1.5084× warm, 1.3335× process vs 1.4592× and 1.2100×). The dedicated VM trial lost on Richards, DeltaBlue, business logic and float. Retain all opt-ins. Repeating the byte-exact differential found no differences. A 200,000-call class churn probe retained zero classes or receivers and a stable payload reference count. GCC ASan and UBSan passed 84 tests. See competitive/coverage/qualified* for the raw measurements and paired tables.

### Portable dispatch

The conditional C switch backend had relied on GNU checked-arithmetic intrinsics and could break out of an inner switch, converting boolean bitwise results to integers. Use a shared next-instruction label and delegate arithmetic lacking overflow checks to the per-operation Python path. Forced portable dispatch on GCC passed 26 tests including signed boundaries and boolean identity. This does not verify an MSVC build.

### Identity after arithmetic

A new reproducer showed that storing and returning an arithmetic result twice materialized distinct floats on native calls (including on 12844c5). Materialize once at the producer unless the immediately following binary/comparison instruction consumes and overwrites the register exactly once or the value is a CPython cached small integer. Remove float object mutation and delegate nonfinite math calls to CPython to preserve domain exceptions. All 28 Object VM and pipeline tests passed. Prior timing archives remain historical evidence and require a new frontier measurement.

### Generalized execution coverage closure (`64020e2` qualification)

Completed derived tables (`frontier.csv`, `frontier-objects.csv`, `frontier-holdout.csv`, `frontier-vm-metrics.csv`) from the post-fix 1,092-worker frontier archives (`frontier.jsonl.gz` 570 workers, `frontier-holdout.jsonl.gz` 270 workers, `frontier-objects.jsonl.gz` 252 workers / 7 blocks) with zero parity failures. Independent 28-case `no_vm` reached `1.7548×` warm / `1.0713×` process (16/28 hits) vs `on` `1.7615×` / `1.0122×` (21/28 hits); 10-case holdout `no_vm` reached `1.5282×` warm / `1.2057×` process (vs PyPy `1.6879×`/`0.5929×`, CinderX `0.5942×`/`0.4308×`). Dedicated 7-block Object VM suite regressed (`0.9176×` warm / `0.8656×` process for `vm`; Richards `0.856×`, DeltaBlue `0.812×`, service `0.683×`), confirming `enable_object_vm=False` remains the default. Full CPython 3.12.16 regression suite passed 398 tests (7 optional skips, 0 failures), 960-case differential oracle bit-exact (`sha256: 4195d1ff...`, 0 mismatches), GCC ASan+UBSan passed 87/87, Zig `ReleaseSafe` passed 17/17 across 7 modules, forced `-DEPONA_PORTABLE_OVM` passed 28/28, Windows ABI symbol audit confirmed zero direct `PyExc_*`/`Py*_Type` data references in `epona_core.o`, and CPython 3.11.18, 3.13.18, 3.14.10, and 3.15.2 all built cleanly and passed 45/45 applicable focused tests (30 expected 3.12-only skips, 0 failures). Published closing report in `docs/research/GENERALIZED_EXECUTION_COVERAGE.md`.


### Semantic frontier archive and integration qualification

The [semantic research archive](https://github.com/mewmix/epona/tree/a8cafa687822fbacb58158163f7d1ccdc693bce5/benchmarks/competitive/semantic) reported 30.8069× warm and 1.2673× process over 22 applications at thresholds 2/2 with JIT disabled. Its mutable-list tracker took 39.93 ms against 7.23 ms for native recomputation. The Object VM, incremental execution, partial execution, guarded records and general semantic substitution remain experimental.

The integration tested whether lazy initialization, exact library pipelines and witnessed kernels pay for admission at public defaults. The [report](../../docs/research/INTEGRATION_QUALIFICATION.md) links source revisions and [raw samples](../competitive/integration/). The initial candidate `239667f` paid a late compiler import on unsupported zero-argument frames. `f47b3fa` avoids that path and recovers when initially small inputs grow. Fresh window analysis used 37.04 ms CPU for imports and 0.92 ms for the instrumented analysis itself.

Compiler-free, three blocks across 83 cases and five arms produced 1,245 matching timed workers. The candidate reached 1.426× warm / 1.043× process on the independent 28, 1.445× / 1.143× on the holdout, 3.957× / 1.042× on the semantic 22 and 14.228× / 2.424× on math. Six independent cases hit and three beat stock both warm and end-to-end. Those six represented 23.3% of stock CPU. Separate sampling estimated 1.67 ms of core and 3.03 ms of hook CPU across that panel. One additional 415-worker block with Zig available matched outputs and reached 1.026× independent and 0.948× semantic process speed.

The 3.12 suite passed 437 tests. The separate record-loop oracle matched 960 cases, GCC sanitizer checks passed 113 tests, portable dispatch passed 54, and 17 distinct Zig unit tests passed. All five Linux minor versions built and loaded. Thirteen opt-in 3.11 semantic hit assertions failed. Negative results include compiler-free window sum and edit process regressions in the primary run, slower unsupported batches and service in repeat tests, and unresolved accelerated control differences. Keep the branch unmerged pending acceptance. Windows and macOS execution remain unverified here.
