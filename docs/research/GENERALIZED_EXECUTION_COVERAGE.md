# Generalized execution coverage

## Integration disposition

The tables below preserve the generalized campaign and its original flags. [Integration qualification](INTEGRATION_QUALIFICATION.md) reports the separate five-way comparison at public defaults. The candidate enables lazy initialization, unified import ownership and guarded standard-library acceleration. The new NetworkX predictor, record loops and generator fusion remain opt-in. The Object VM, partial execution and broader object paths stay off. The default library checks now include code identity of the statistics ratio helper and dataclass recursion helper. An initially small semantic workload can be reconsidered when its inputs grow.

## Archived decision

**Decision — keep the Object VM disabled by default (`enable_object_vm=False`), and separate profitable library/record-loop production candidates from experimental capabilities.** On the post-fix frontier checkpoint (`64020e2` / `615818c`, following the numeric-identity and portable-dispatch repairs), disabling the Object VM (`no_vm`) outperformed enabling it (`on`) in complete processes on the frozen 28-case independent portfolio (**1.0713×** vs **1.0122×** geometric mean, **1.7548×** vs **1.7615×** warm, 16/28 vs 21/28 native-hit coverage) while achieving **1.5282×** warm / **1.2057×** process on the 10-case frozen holdout. On the dedicated 7-block Object VM benchmark suite (`frontier-objects`), the Object VM regressed both warm and process geometric means (`0.9176×` warm / `0.8656×` process for `vm` alone; `0.9449×` / `0.8463×` for `on`), losing to stock CPython 3.12 on `pyperf_richards` (`0.751×`–`0.856×`), `pyperf_deltablue` (`0.812×`–`0.873×`), and `service` (`0.653×`–`0.683×`).

The research branch `research/generalized-execution-coverage` starts from validated `main` (`bf30e41`, matching `v0.1.0.dev31`). Raw archives, derived paired CSVs, differential outputs, and profiling traces are preserved under [`benchmarks/competitive/coverage/`](https://github.com/mewmix/epona/tree/5475d1889ff505d9aafec62a6e41fc13be0557c0/benchmarks/competitive/coverage/) and summarized in [`benchmarks/empirical/OPTIMIZATION_LEDGER.md`](../../benchmarks/empirical/OPTIMIZATION_LEDGER.md).

---

## Methodology and benchmark suites

All timed comparisons use randomized fresh-process blocks (`benchmarks/competitive/coverage/qualify.py` + `measure.py`) with `PYTHONHASHSEED=0`, `OPENBLAS_NUM_THREADS=1`, and `POLARS_MAX_THREADS=1` on Linux x86-64 (Intel Xeon @ 2.30 GHz, CPython 3.12.16, Zig 0.14.1). Every worker checks output parity (exact SHA-256 digest on 37/38 frozen cases and 10/10 holdout cases; deterministic `math.fsum` semantic parity within `1e-11` on `polars` due to upstream non-deterministic float mean summation order).

- **Frozen 38-case portfolio (`portfolio.py`):** 20 pure-Python / stdlib / pure-Python-library workloads + 8 compiled-library workloads = **28 independent cases**, plus **10 controls** (3 non-Ethereum controls: `pyperf_spectral_norm`, `pyperf_fannkuch`, `graph_overlap_control`; 7 Ethereum controls).
- **Frozen 10-case holdout (`holdout.py`):** `service`, `rules`, `dependencies`, `settings`, `wire`, `text`, `routes`, `samples`, `batches`, `hashes`, frozen prior to evaluation.
- **Dedicated Object VM panel (`OBJECTS`, 9 cases, 7 blocks):** `pyperf_richards`, `pyperf_deltablue`, `pyperf_float`, `service`, `nested`, `mutate`, `small`, `polymorphic`, `closure`.
- **Startup and lazy-import panel (`startup_blocks.py`, 7 blocks):** import, install, uninstall, first-hit latency, short and long process cost.

---

## Frontier performance summary (post-identity and portable-dispatch fixes)

Measurements below summarize [`frontier.jsonl.gz`](https://github.com/mewmix/epona/tree/5475d1889ff505d9aafec62a6e41fc13be0557c0/benchmarks/competitive/coverage/frontier.jsonl.gz) (570 processes, 3 blocks), [`frontier-holdout.jsonl.gz`](https://github.com/mewmix/epona/tree/5475d1889ff505d9aafec62a6e41fc13be0557c0/benchmarks/competitive/coverage/frontier-holdout.jsonl.gz) (270 processes, 3 blocks), and [`frontier-objects.jsonl.gz`](https://github.com/mewmix/epona/tree/5475d1889ff505d9aafec62a6e41fc13be0557c0/benchmarks/competitive/coverage/frontier-objects.jsonl.gz) (252 processes, 7 blocks), paired against concurrent `stock` CPython 3.12.16 (`ratio = stock / candidate`, so `>1.0×` is faster). All 1,092 timed workers and all diagnostic workers matched output parity with zero errors.

### Frozen 28-case independent portfolio and controls (`frontier.csv`)

| Mode | Independent warm geomean | Independent process geomean | Non-Eth controls warm / proc | Eth controls warm / proc | Independent native hits | Missed-case warm geomean |
| --- | ---: | ---: | ---: | ---: | :---: | ---: |
| `stock` | 1.0000× | 1.0000× | 1.0000× / 1.0000× | 1.0000× / 1.0000× | 0/28 | — |
| `off` (default flags) | 1.0944× | 0.9154× | 6.9997× / 1.9166× | 7.9630× / 0.9686× | 3/28 | 0.9842× |
| `c870074` (Phase 1 baseline) | 1.1979× | 0.9558× | 6.9052× / 1.9295× | 8.6074× / 1.0146× | — | — |
| **`no_vm` (recommended research set)** | **1.7548×** | **1.0713×** | **6.6174× / 1.8271×** | **8.5014× / 0.9628×** | **16/28** | **1.0404×** |
| `on` (all flags incl. Object VM) | 1.7615× | 1.0122× | 6.9726× / 1.8662× | 8.8181× / 0.9523× | 21/28 | 1.1295× |

### Selected per-workload frontier results (`no_vm` vs `on`, paired vs `stock`)

| Case | Category | `no_vm` warm | `no_vm` proc | `no_vm` hits | `on` warm | `on` proc | `on` hits | Primary mechanism |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `statistics` | stdlib | **38.652×** | **1.746×** | 3 | 40.653× | 1.669× | 3 | Exact dyadic Zig `statistics._ss` |
| `networkx` | library | **14.509×** | **1.282×** | 3 | 14.720× | 1.279× | 3 | Native CSR Jaccard link prediction |
| `serialize` | stdlib | **7.350×** | **2.688×** | 36,000 | 7.951× | 2.928× | 36,000 | Native `dataclasses.asdict` fast path |
| `packets` | Tier 3 | **4.583×** | 0.992× | 3 | 4.668× | 1.017× | 3 | Virtual binary record VM |
| `invoice` | record loop | **2.162×** | **1.077×** | 20 | 2.075× | 1.050× | 20 | Guarded record loop + leaf method inline |
| `stream` | generator | **2.094×** | 0.870× | 20 | 2.604× | 0.822× | 20 | Generator fusion + record projection |
| `csv` | stdlib | **1.992×** | **1.447×** | 44,997 | 2.048× | 1.478× | 44,997 | Native `csv.DictReader` row projection |
| `payroll` | record loop | **1.826×** | 0.949× | 20 | 1.831× | 0.916× | 20 | Guarded dict-record loop |
| `stocktake` | record loop | **1.584×** | **1.115×** | 20 | 1.661× | 1.188× | 20 | Guarded attribute record loop |
| `shipping` | record loop | **1.473×** | 0.965× | 20 | 1.490× | 0.974× | 20 | Guarded slotted record loop |
| `dispersion` | record loop | **1.430×** | 0.990× | 20 | 1.873× | 0.950× | 20 | Ordered float stream + compensated sum |
| `transform` | comprehension | **1.249×** | **1.034×** | 20 | 1.144× | 0.990× | 20 | PEP 709 dict-comprehension record loop |
| `centroid` | record loop | **1.197×** | **1.043×** | 20 | 1.154× | 0.939× | 20 | Guarded 2-tuple record loop |
| `jinja` | Tier 1 | **1.885×** | **1.057×** | 12,000 | 1.721× | 0.895× | 12,000 | SIMD HTML escape |
| `django_template` | Tier 1 | **1.443×** | 0.939× | 4,800 | 1.308× | 0.920× | 4,824 | SIMD HTML escape |
| `pyperf_richards` | OOP | 1.018× | 0.951× | 0 | **0.832×** | **0.740×** | 914,499 | Object VM regresses vs 3.12 interpreter |
| `pyperf_deltablue` | OOP | 1.022× | 0.974× | 0 | **0.822×** | **0.819×** | 71,809 | Object VM regresses + 15.5 ms compile |
| `sympy` | symbolic | 0.899× | 0.889× | 0 | **0.809×** | **0.742×** | 1,714 | 40.2 ms Object VM compile overhead |

### Frozen 10-case holdout (`frontier-holdout.csv`)

| Mode / Runtime | Holdout warm geomean | Holdout process geomean | Native hits | Notable wins (`warm / proc`) |
| --- | ---: | ---: | :---: | --- |
| `stock` (CPython 3.12.16) | 1.0000× | 1.0000× | 0/10 | — |
| `stock314` (CPython 3.14) | 1.1984× | 1.0011× | — | — |
| `cinder` (CinderX 3.14) | 0.5942× | 0.4308× | — | High startup & JIT tax |
| `pypy` (PyPy 3.11) | 1.6879× | 0.5929× | — | `service` 6.99× warm, `routes` 4.32× warm; `hashes` 0.06× |
| `off` (Epona defaults) | 1.0457× | 0.9851× | 0/10 | — |
| **`no_vm`** | **1.5282×** | **1.2057×** | **3/10** | `samples` 5.61×/2.24×, `wire` 2.95×/2.25×, `text` 2.53×/1.87× |
| `on` | 1.5413× | 1.2452× | 5/10 | Adds `service` (**0.840×** warm) & `dependencies` (**0.966×** warm) |

### Ablation study (`frozen-final` / `ablation.csv`, 1,254 processes)

Paired ratio `omitted_mode / on` on the 28 independent cases (values `<1.0` mean omitting that feature *improves* runtime; values `>1.0` mean omitting that feature *hurts* runtime):

| Omitted capability | Paired warm (`omitted / on`) | Paired process (`omitted / on`) | Interpretation |
| --- | ---: | ---: | --- |
| `no_lib` (omit `enable_library_pipelines`) | **1.3132×** | **1.0410×** | Largest single contributor (`statistics`, `asdict`, `csv`, `networkx`) |
| `no_tier1` (omit Tier 1 hooks) | **1.3100×** | **1.0342×** | Strong win (`jinja`, `django_template`, Ethereum controls) |
| `no_records` (omit `enable_record_loops`) | **1.0605×** | **1.0089×** | Clear warm win on record/stream/dispersion loops |
| `no_conv` (omit normalized convolution) | 1.0112× | 1.0134× | Positive on convolution controls, neutral on independent set |
| `no_guarded` (omit guarded object lookups) | 0.9850× | 1.0023× | Small positive on `babel` (13,512 hits), low portfolio impact |
| `eager` (disable `lazy_initialization`) | 0.9309× | 0.9953× | Lazy init saves 4.07 ms on cold install (`startup.jsonl.gz`) |
| `no_gen` (disable generator fusion) | 0.8968× | 0.9528× | Interacts with Object VM admission in combined mode |
| **`no_vm` (omit `enable_object_vm`)** | **0.8967×** | **0.9296×** | **Omitting Object VM improves both warm (-10.3%) and process (-7.0%)** |

### Startup overhead (`startup.jsonl.gz`, 7 randomized blocks)

Lazy initialization cut `epona.install()` median latency from `6.28 ms` (`eager`) to `2.21 ms` (`lazy`), keeping short-lived process overhead bounded (`15.23 ms` vs `10.64 ms` stock; `18.97 ms` eager; `20.41 ms` at `d0dc945`).

---

## Object VM negative result and root-cause analysis

Following the numeric identity repair (`615818c`, materializing arithmetic results once unless immediately consumed and overwritten, eliminating float object mutation, and delegating non-finite math domain errors to CPython) and portable dispatch repair (`8d34208`), the 7-block dedicated Object VM panel (`frontier-objects.csv` & `frontier-vm-metrics.csv`) measured:

| Case | `stock` warm (ms) | `vm` warm ratio | `on` warm ratio | `vm` hits | VM % wall | Slow ops / skipped |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `pyperf_float` | 4.26 | **1.129×** | **1.185×** | 300,020 | 99.9% | 20 call / 20 binop |
| `small` | 0.45 | 1.014× | 1.178× | 0 | 0.0% | 50 skipped by trial |
| `nested` | 0.16 | 1.012× | 1.037× | 0 | 0.0% | 50 skipped by trial |
| `mutate` | 0.18 | 0.990× | 0.989× | 0 | 0.0% | 99 skipped by trial |
| `closure` | 0.19 | 0.976× | 0.965× | 0 | 0.0% | 50 skipped by trial |
| `polymorphic` | 0.39 | **0.868×** | 1.015× | 68,350 | 99.8% | 0 slow |
| `pyperf_richards` | 40.76 | **0.856×** | **0.751×** | 6,097,680 | 99.9% | 0 slow |
| `pyperf_deltablue` | 3.35 | **0.812×** | **0.873×** | 481,705 | 83.4% | 480 attr / 660 binop / 790 skip |
| `service` | 0.70 | **0.683×** | **0.653×** | 9,720 | 5.1% | 193,651 skipped |
| **Geomean (9 cases)** | — | **0.9176×** | **0.9449×** | 5/9 (`vm`) | — | Process: **0.8656×** / **0.8463×** |

SIGPROF PC sampling (`frontier-profile.jsonl`) and the distribution shift microbenchmark (`distribution.py` / `distribution*.json`) explain why:
1. **Boxed register & refcount traffic:** Preserving exact Python object identity forces materialization and `Py_INCREF`/`Py_DECREF` traffic at nearly every register boundary, matching or trailing CPython 3.12's specializing adaptive bytecode interpreter (PEP 659) which operates directly on the C evaluation stack with inline caches.
2. **Per-input trial overhead on short callees:** On `service` (short method called ~200k times), the input-sensitive cost trial skipped 193,651 calls cleanly, yet the hash/trial probe and vectorcall interception still cost ~32% warm overhead.
3. **Distribution shifts (`distribution*.json`):** When the same function alternates between property-heavy `Computed` objects and plain `Item` instances, per-input trials keep slow-input hits `<1%` (`20/2560`), achieving `1.14×–1.54×` on plain `Item` blocks but `0.72×–0.79×` on `Computed` blocks when method calls are present.

**Architectural takeaway:** Re-interpreting Python's object-level opcodes in C cannot reliably beat CPython 3.12+ in steady state. Meaningful acceleration comes from **semantic optimization**—eliminating work algebraically, interprocedurally, or algorithmically rather than re-interpreting the same dynamic operations.

---

## Production candidates vs experimental capabilities

| Capability | Config flag (default) | Qualification evidence | Recommendation |
| --- | --- | --- | --- |
| **Lazy Tier 1/2/3 initialization & unified stdlib hook ownership** | `lazy_initialization=True` | Install `6.28 → 2.21 ms`; single-owner rollback & reentrant uninstall verified | **Production candidate** |
| **Exact dyadic Zig `statistics._ss`** | `enable_library_pipelines` (`False`) | **38.65×** warm / **1.75×** proc (`statistics`), **5.61×** / **2.24×** (`samples`); 0 ULP diffs; Zig `ReleaseSafe` + ASan clean | **Production candidate** (promote after cross-OS wheel CI) |
| **Native `dataclasses.asdict` fast path** | `enable_library_pipelines` (`False`) | **7.35×** warm / **2.69×** proc (`serialize`), **2.95×** / **2.25×** (`wire`); atomic leading-field snapshot preserves `deepcopy` & custom hooks | **Production candidate** |
| **Native `csv.DictReader` row projection** | `enable_library_pipelines` (`False`) | **1.99×** warm / **1.45×** proc (`csv`), **2.53×** / **1.87×** (`text`); clean continuation across uninstall/mutation | **Production candidate** |
| **Native NetworkX CSR link prediction (`jaccard_coefficient`)** | `enable_library_pipelines` (`False`) | **14.51×** warm / **1.28×** proc (`networkx`); version-guarded & declines custom hash keys | **Production candidate** |
| **Guarded record loops + generator fusion** | `enable_record_loops` (`False`), `enable_generator_fusion` (`True`) | **1.20×–2.60×** warm on 8 record/stream/dispersion cases; 960-case differential bit-exact; CPython 3.12 specific | **Experimental (opt-in)** until generalized across 3.12–3.15 via Semantic IR |
| **Normalized convolution recognition** | `enable_normalized_convolution` (`False`) | Covers temporary names, reordered operands, expanded assignment; positive controls pass | **Experimental (opt-in)** — fold into Semantic IR / algebraic rewriter |
| **Guarded object lookups** | `enable_guarded_objects` (`False`) | Small gain on `babel` (`1.015×`), CPython 3.12 specific | **Experimental (opt-in)** |
| **Guarded Object VM** | `enable_object_vm` (`False`) | Negative geomean (`0.918×` warm / `0.866×` proc); hurts `richards`, `deltablue`, `service`, `sympy` | **Experimental / disabled by default** (do not expand for hit counts) |

---

## Verification, sanitizers, Windows ABI, and compatibility matrix

### Correctness and sanitizer qualification (CPython 3.12.16, Linux x86-64)

- **Full regression suite (`PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 pytest`):** **398 passed, 7 optional skips, 0 failed**.
- **960-case differential oracle (`benchmarks/competitive/coverage/differential.py`):** **0 mismatches**, 59 exact exception matches, `sha256: 4195d1ff16d7c78beb5054702e67ffbc38403a6e7c07a295acbb092895b75905`, 783 native hits, 173 guard fallbacks.
- **GCC AddressSanitizer + UndefinedBehaviorSanitizer (`benchmarks/competitive/coverage/sanitize.sh`):** **87 passed, 0 sanitizer errors** across `module_core.c`, `eval_hook.c`, `object_vm.h`, `record_loop.h`, `dataclass_fast.h`, `csv_fast.h`, `guarded_lookup.h`, and `json_bridge.cpp`.
- **Zig `ReleaseSafe` unit tests:** `ntt.zig` (6/6), `core_simd.zig` (2/2), `set_algebra.zig` (2/2), `record_loop.zig` (1/1), `stats_exact.zig` (2/2), `text_kernels.zig` (1/1), `graph_kernels.zig` (3/3) — **17/17 passed**.
- **Forced portable Object VM dispatch (`-DEPONA_PORTABLE_OVM`):** **28/28 passed** across `test_object_vm.py`, `test_object_qualification.py`, and `test_phase3_pipelines.py` without GCC computed-goto or `__builtin_*_overflow` intrinsics.

### Windows ABI boundary audit

- **`_epona_core` (`Py_LIMITED_API = 0x030B0000`):** Inspected undefined symbols in `build/native/epona_core.o` (`nm --undefined-only`) and scanned all `native/*.zig` files. Zero direct references to CPython DLL data symbols (`PyExc_*`, `Py*_Type`, `_Py_NoneStruct`, `_Py_TrueStruct`, `_Py_FalseStruct`) exist in Zig objects; every exception and type check crosses through C bridge shims in `native/module_core.c` (preserving the `bf30e41` Windows ABI linkage fix).
- **`_epona_hook` & portable C11/MSVC paths:** `native/platform_compat.h` maps `_MSC_VER` attributes/TLS (`__declspec`), `_WIN32` QPC timer and `LoadLibraryExW`/`GetProcAddress`, and `native/object_vm.h` guards computed-goto dispatch and `__builtin_*_overflow` behind `#if (defined(__GNUC__) || defined(__clang__)) && !defined(EPONA_PORTABLE_OVM)`. Note: Linux testing with `-DEPONA_PORTABLE_OVM` validates the portable control-flow and arithmetic logic; actual MSVC compilation/linking remains validated by Windows CI runners.

### Interpreter compatibility matrix (Linux x86-64, GIL-enabled CPython 3.11–3.15)

| Interpreter | Build (`_epona_core` + `_epona_hook`) | Native & guard suite | Notes |
| --- | :---: | :---: | --- |
| CPython 3.11.18 | Verified | **45 passed, 30 skipped, 0 failed** | 3.12-only paths (`record_loop`, `object_vm`, `guarded_lookup`, PEP 709) cleanly decline/skip; NetworkX 3.6.1 verified |
| CPython 3.12.16 | Verified | **398 passed, 7 optional skips** + **87 ASan/UBSan** | Full feature coverage (all tiers, pipelines, record loops, guarded objects, Object VM) |
| CPython 3.13.18 | Verified | **45 passed, 30 skipped, 0 failed** | Core + hook + library pipelines + structural/math kernels; NetworkX 3.7 verified |
| CPython 3.14.10 | Verified | **45 passed, 30 skipped, 0 failed** | Core + hook + library pipelines + structural/math kernels; NetworkX 3.7 verified |
| CPython 3.15.2 | Verified | **45 passed, 30 skipped, 0 failed** | Core + hook + library pipelines + structural/math kernels; NetworkX 3.7 verified |

---

## Reproduction on the archived generalized branch

```bash
git worktree add --detach /tmp/coverage-archive 5475d1889ff505d9aafec62a6e41fc13be0557c0
cd /tmp/coverage-archive
# Build native extensions (CPython 3.12 + Zig 0.14.1)
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python -e '.[dev]' haversine utm numpy
.venv/bin/python native/build_native.py

# Full regression suite, Zig tests, differential oracle, and ASan+UBSan
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 EPONA_CACHE_DIR=/tmp/epona_test_cache .venv/bin/python -m pytest -ra
.venv/bin/python -m ziglang test -O ReleaseSafe -lc native/ntt.zig
.venv/bin/python -m ziglang test -O ReleaseSafe native/core_simd.zig
.venv/bin/python -m ziglang test -O ReleaseSafe native/set_algebra.zig
.venv/bin/python -m ziglang test -O ReleaseSafe native/record_loop.zig
.venv/bin/python -m ziglang test -O ReleaseSafe native/stats_exact.zig
.venv/bin/python benchmarks/competitive/coverage/differential.py
PATH="$(pwd)/.venv/bin:$PATH" bash benchmarks/competitive/coverage/sanitize.sh

# Regenerate paired tables from archived raw measurements
python3 benchmarks/competitive/coverage/qualification_report.py
```
