# Epona integration qualification

**Disposition — hold for review.** The independent process gain was 4.3%, but steady-state regressions and CPython 3.11 native-hit failures remain open. The candidate is on `integration/qualified-semantic-runtime`. Main and both research branches remain unchanged. No release workflow ran as part of this qualification.

## Boundary

| Revision | Role |
| --- | --- |
| `bf30e41c7d1cb7ef9b7af7c3e783f667a4a8af5d` | Main base and comparison |
| [`5475d1889ff505d9aafec62a6e41fc13be0557c0`](https://github.com/mewmix/epona/tree/5475d1889ff505d9aafec62a6e41fc13be0557c0/benchmarks/competitive/coverage) | Generalized source snapshot and original evidence |
| [`a8cafa687822fbacb58158163f7d1ccdc693bce5`](https://github.com/mewmix/epona/tree/a8cafa687822fbacb58158163f7d1ccdc693bce5/benchmarks/competitive/semantic) | Semantic source snapshot and original evidence |
| `239667fe8db31cc8d8ddedef357fa605d88054ac` | Selected runtime, restricted defaults, guards, arithmetic fixes and tests |
| `f47b3fa93c40ae03957e0901d7e07554961d02ea` | Final measured runtime, size recovery, zero-argument admission and bytecode compatibility |

The frozen fixtures and final cache tests are in `336fa34f74628f618aca50eb8ccf5341043edad9`. The two integration commits above contain the runtime delta. The qualification files and further tests are separate. Research commits were selected by capability from their final trees. No merge commits, dependency updates, wheel-target edits or release workflow changes are included. The historical methods and results are in [generalized coverage](GENERALIZED_EXECUTION_COVERAGE.md) and [semantic frontier](SEMANTIC_OPTIMIZATION_FRONTIER.md).

<details>
<summary>Source commits touching runtime, setup or tests between the base and frontier</summary>

```text
36b916b911fc863d73c4aecb1e760bee67ceb08d Guard object layouts and leaf dispatch for ordered mixed-record loops in Zig [skip ci]
001a0e7e7dc36892a9f9d09968e175932c08f524 Preserve builtin summation, optional fields and early loop exits with fresh-process parity tests [skip ci]
4b87dfc28bc25af8a223d24358fd7728edab0f73 Restore inherited JSON decoder lookup and isolate GC callback qualification [skip ci]
1b275eacc1e60425a96493830e9edcaa0f5c71e0 Normalize exact convolution updates across local aliases and operand order [skip ci]
40f88ec7fabb78a23be4139fe87731320d4c1e69 Guard polymorphic record reads and recover from unsupported initial layouts [skip ci]
2da0822a0397605a7340af82dc4180184de12251 Phase 2: Guarded Object VM, dataclass asdict, and NetworkX link prediction [skip ci]
d0dc94500a0d51d1524e94698294b2b9247ce8fb Phase 3: Generator fusion, PEP 709 record comprehensions, csv.DictReader, exact statistics._ss, and OVM closures [skip ci]
77e591847d4f19028eb18c1286a6cede27eea1e5 Stage new files
48ab566c5b0e8cdb6f475f6e35f23d5c97a40de3 Stage new changes
7daf483b1ff89d5deab2fea8a8bb615185e48ca6 Verify recovery, repair lazy hook ownership and freeze holdout [skip ci]
b9f4133c37547ff9859e1a1f972d1ccda38f7694 Bound Object VM trials by input shape and preserve numeric identity on reads [skip ci]
e1de4f7d201b914fb8bb8719f0f60068c8ca479f Unify lazy hook ownership, guard library implementations and preserve CSV continuation [skip ci]
12844c5208869c19c30903f0e3265b344692cdb4 Preserve callback order, bound VM costs and publish ablation evidence [skip ci]
8d3420834040e980b51b55d47481fd04d160867b Repair portable Object VM arithmetic and switch dispatch [skip ci]
615818c7e87749d40d102d920b2771d4559e02cf Preserve computed numeric aliases and CPython math exceptions [skip ci]
5c0eb1528399ae41fcbb443c14cccfcae5f6ebf8 Implement Phases 2-8 semantic IR, interprocedural analysis, rewrites, planner, incremental & frontier kernels [skip ci]
a8cafa687822fbacb58158163f7d1ccdc693bce5 Stage more changes from agent run
```

</details>

## Public installation

```python
import epona
epona.install()
```

The hot threshold stays at 16 and the loop threshold at two. The default JIT option stays on. All comparison workers ran without a Zig executable or ziglang package. The install uses the existing precompiled core, native hook and fallback paths. The development environment separately included Zig 0.14.1. The only required runtime package remains packaging.

| Capability | Candidate behavior and reason |
| --- | --- |
| Lazy initialization and import handling | On. One owner handles lazy activation and restoration, including rollback and overlapping installs. |
| Statistics | On for recognized CPython implementations. Exact dyadic arithmetic with bounded integer intermediates, fallback for unsupported values. Check helper code and dependency identity. |
| Dataclasses and CSV | On for recognized 3.12 implementations. Preserve field order, original objects, deep-copy hooks and custom factories. If an input callback changes a reader after consumption, finish the same row without reading it twice. |
| Existing dispatch | Retain main's scan, aggregation, set, Ethereum, mathematical and other qualified backends. |
| Semantic frontend and planner | On with restricted 3.12 witnesses and the existing profitability check. Homogeneous Hamming and two-row edit distance, 2D integer radius counts, sliding min/max and exact integer sums. Broader matches, helper inlining, SOS and general rewrites require `enable_experimental_semantics=True`. |
| NetworkX link prediction | `enable_networkx_link_prediction=False`. Mutation and custom hash probes pass, but general class and descriptor equivalence remains unqualified. Existing graph controls stay enabled. |
| Record loops and generator fusion | `enable_record_loops=False`. The generator flag only applies inside that opt-in. Receiver and callback behavior still need independent qualification. |
| Other experiments | Object VM, guarded object lookup, partial execution, incremental reuse and normalized convolution are off. Historical gains on individual cases do not override the broader negative evidence. |

### Semantic boundary

The default gate checks code flags, arity, names, constants, exact types and globals/builtins. The existing witness comparison covers nested generator code and exception tables. Edit distance has its own template comparison. A trailing slice or user helper prevents the corresponding default match. Rebinding a dependency or changing code must invalidate the plan. Opt-in tests exercise mutable defaults, rebinding through sibling closures, class changes, replacement functions, threads and observer callbacks. No additional proof of arbitrary Python helper purity is assumed.

The native audit covered borrowed and owned results, argument aliases, exception paths, repeated calls and fallback after failed guards. Window extrema return the first winning object, float sums decline and NaNs in float extrema decline. Checked distance arithmetic covers opposite signed 64-bit endpoints and neighboring grid keys. A failed UTF-8 conversion falls back for unpaired surrogates. The experimental subset kernel retains its untouched first object. Differential tests exercise both execution and rejection. The evidence is limited to the tested cases.

## Admission cost

Median process CPU milliseconds across seven fresh workers per shape and revision. The probe imports Epona and its pipeline first, times the semantic package import, then wraps the real optimizer. Nested stage times are exclusive. The total includes instrumentation, guard validation and unassigned overhead. Individual medians need not sum. These probes deliberately run both shapes offline to show costs avoided by the gate.

| Revision and shape | Import | Normalize | IR | Calls | Rewrite | Plan | Guards | Analysis total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Frontier window | 43.155 | 0.187 | 0.257 | 0 | 0.003 | 0.013 | 0.039 | 0.532 |
| Candidate window | 37.039 | 0.188 | 0.313 | 0 | 0.004 | 0.015 | 0.331 | 0.917 |
| Frontier helper | 45.584 | 0.219 | 0.168 | 0.104 | 0.199 | 0.040 | 0.055 | 0.890 |
| Candidate helper, bypassed by default | 45.762 | 0.331 | 0.252 | 0.140 | 0.216 | 0.045 | 0.439 | 1.558 |

Cold imports dominate. The earlier 56–63 ms wall-clock numbers came from another host and Python patch level. These CPU measurements cannot decompose that historical run exactly. Guard construction costs more in the candidate. Unsupported shapes avoid semantic imports and witness compilation where the structural filter rejects early. The default lazy path also rejects trivial zero-argument accessors and unsupported mutable captures before importing the pipeline.

A stale negative manifest could hide an eligible semantic plan. Qualified admission now precedes that rejection. Small inputs use the existing batch wait state, allowing a later large signature to attach without repeated compilation. Tests cover Hamming, sliding maximum and spatial counts. Semantic attempts charge the shared 128-compilation and 15,000 ms process limits, including declined attempts. These are admission cutoffs and can be exceeded by the last in-flight attempt. Disk trimming applies separately to 256 manifests and 256 library files. Inline limits are three levels, eight calls and 192 bytes per callee. No new compilation cache was added.

## Performance

Each cell gives warm / whole-process speedup over stock CPython (1.000 / 1.000). These are the three-block compiler-free comparisons using the public defaults. Generalized and frontier use their own public defaults, so the generalized arm differs from the archived `no_vm` research ablation.

| Panel | Main | Generalized | Frontier | Candidate |
| --- | ---: | ---: | ---: | ---: |
| Original 38 | 1.787 / 1.022 | 1.670 / 1.017 | 1.571 / 0.944 | 2.227 / 1.096 |
| Independent 28 | 1.093 / 0.958 | 1.056 / 0.950 | 1.004 / 0.881 | 1.426 / 1.043 |
| Controls 10 | 7.078 / 1.227 | 6.016 / 1.231 | 5.505 / 1.145 | 7.759 / 1.259 |
| Ethereum 7 | 7.038 / 1.032 | 6.083 / 1.062 | 5.215 / 1.025 | 8.538 / 1.101 |
| Holdout 10 | 1.019 / 0.949 | 0.994 / 0.955 | 0.982 / 0.843 | 1.445 / 1.143 |
| Semantic 22 | 1.380 / 1.039 | 1.264 / 0.984 | 20.769 / 1.240 | 3.957 / 1.042 |
| Math 13 | 14.264 / 2.440 | 14.315 / 2.500 | 16.056 / 2.531 | 14.228 / 2.424 |

The 1,245 timed workers matched the output oracle. Maximum Polars absolute error was 4.98e-14 or less. The median across workload medians for import plus install was 4.56 ms for the candidate and 6.46 ms for main. Median peak RSS was 18,712 and 18,752 KiB respectively. Process comparisons include contention and scheduling on a shared host. The independent process margin is modest.

### Candidate coverage and measured CPU

Times in milliseconds per prescribed batch summed across the panel. The hit-stock column shows stock CPU for the complete workloads with hits and their share of total stock CPU. Core and hook are separate sampled CPU residency estimates. Tier 3 is a separate dispatch timer and overlaps the sampled measurements. See the definitions below.

| Panel | Cases with hits | Profitable cases | Hit-stock CPU and share | Core CPU | Hook CPU | Tier 3 elapsed |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Original 38 | 16 | 10 | 704.18 (59.1%) | 103.27 | 6.63 | 135.34 |
| Independent 28 | 6 | 3 | 148.16 (23.3%) | 1.67 | 3.03 | 0.86 |
| Controls 10 | 10 | 7 | 556.02 (100%) | 101.60 | 3.60 | 134.48 |
| Ethereum 7 | 7 | 4 | 55.85 (100%) | 1.93 | 0.00 | 0.00 |
| Holdout 10 | 3 | 3 | 659.43 (39.8%) | 4.71 | 18.38 | 0.00 |
| Semantic 22 | 9 | 6 | 716.11 (41.2%) | 60.67 | 0.86 | 69.58 |
| Math 13 | 10 | 8 | 4465.96 (99.9%) | 23.64 | 0.04 | 65.55 |

### Zig available

A separate [415-worker block](../../benchmarks/competitive/integration/withzig.csv) exposed Zig 0.14.1 on PATH and kept the same public defaults. Every output matched. The candidate measured 2.079× / 1.027× on the original 38, 1.359× / 1.026× on the independent subset, 1.392× / 1.110× on the holdout, 4.294× / **0.948×** on semantic, 8.945× / 0.978× on Ethereum and 14.330× / 2.400× on math. One block gives a directional check only. Fannkuch, gas prefix and k-means had zero warm hits with Zig on both main and the candidate. The candidate recorded 201.45 ms compilation for polynomial multiplication. Compiler availability affects dispatch, compilation and hit counts even when the flag is unchanged.

### Negative results and repeat checks

* In the [initial run](../../benchmarks/competitive/integration/initial.jsonl.gz) Ethereum ABI and Polars measured 0.52× and 0.18× warm. Late, rejected zero-argument compilation imported the pipeline during the timed batch. After the admission repair, they measured 12.58× and 0.90× warm. The three-block longer check measured 15.17× and 0.83× against stock. Polars had zero hits.
* The three profitable independent cases were statistics (42.85× warm, 2.02× process), serialization (8.11×, 2.92×) and CSV (1.95×, 1.49×). Jinja, Django templates and packets had hits and lost process time. The holdout gains came from samples, wire and text. The candidate keeps nine of the frontier's 18 semantic hit cases, including four cases already hit by main.
* Window sum and edit distance measured 0.63× and 0.97× process despite 27.27× and 821.64× warm speedups. Window compilation ranged from 33.69 to 201.94 ms across three workers, including a 183.53 ms median. In a separate five-block repeat, process ratios for rolling maximum, window sum, spatial counting, Hamming and edit distance were 1.108×, 1.334×, 1.819×, 1.802× and 1.180×. The original negative samples remain in the primary table.
* Some accelerated controls were slower than main in the short run. After 25 additional warmups and at least 100 calls, candidate CPU ratios against main recovered to 1.13× on checksum, 2.13× on RLP, 1.01× on graph overlap, 1.07× on range minima and 1.32× on Jinja. Polynomial multiplication measured 0.55× wall and 1.16× CPU. Django templates, filtered map and k-means distances remained at 0.93×, 0.96× and 0.95× CPU. These differences remain unresolved.
* The longer unsupported check showed 0.78× warm on batches, 0.79× on service and 0.87× on settings. A separate nine-pair alternating install/uninstall probe in the same process measured median off/on CPU ratios of 0.900, 0.935 and 0.991. Packaging, Polars, DeltaBlue and Pydantic measured 1.048, 1.166, 1.002 and 1.203 respectively. All seven reported zero hits. These controls cannot establish negligible overhead on every unsupported workload.

**Merge gate** — Output parity, bounded admission checks, compiler-free hits and positive independent process medians are supported by these runs. Unresolved accelerated regressions, unsupported overhead and the 3.11 opt-in failures prevent unconditional acceptance. No lowering of thresholds or removal of negative cases was used to clear a gate.

### How to read the measurements

[Per-workload medians](../../benchmarks/competitive/integration/workloads.csv) and [panel summaries](../../benchmarks/competitive/integration/panels.csv) are derived from [raw workers](../../benchmarks/competitive/integration/). The 38 original workloads comprise 28 independent cases and ten controls including seven Ethereum cases. The holdout adds ten, the semantic portfolio adds 22 and the math panels add 13, including unsupported cases. There are 83 distinct workloads. Subsets must not be added twice.

* Linux x86-64 GIL CPython 3.12.14, one pinned CPU per worker on a shared cloud host. Fixed hash seed, one BLAS and Polars thread, separate disk caches, unchanged frozen inputs. Each of three blocks randomizes workload and arm order. The candidate is a wheel. Baselines use the corresponding built trees with the same pinned benchmark environment. Stock omits installation.
* Wall time starts in the parent before spawning and ends after exit. It includes imports, setup, first call, warmup, batched calls, counters, shutdown and digest work. First call excludes setup and installation. Warm time is elapsed per call in the measured batch. It includes any late admission. Compilation is reported Tier 3 telemetry for the process. It excludes some loader, failed-probe and hook work. RSS is the worker high-water mark in KiB.
* Original and holdout workers warm up five more times after the first call. Original batches use 100 Ethereum calls, 20 for the first eight Python applications and three otherwise. Holdout uses 50. Semantic workers warm up once more and use the archived stock profile to target 150 ms within 5–250 calls. Math uses each original fixture's repetition count including its first invocation.
* Speedups divide median stock wall time by median arm wall time per case. Panels use equal-weight geometric means. A hit case has a positive median warm hit delta. Semantic counts use registered targets and other cases use process counters, which can include nested library operations. A profitable case must also beat stock in both warm and process medians. Three blocks are descriptive and do not establish significance.
* Stock CPU share sums median stock process CPU per call times the prescribed batch size for hit cases, divided by the corresponding total across all cases. It includes unaccelerated work in those applications. The separate diagnostic run enables level-three telemetry. Its successful Tier 3 dispatch times include wrappers and guards and exclude other tiers.
* For native CPU accounting a separate single-threaded Linux SIGPROF run samples actual instruction pointers over at least 250 ms of process CPU per workload after warmup. Multiply the fraction in each extension by CPU time per call and scale to the frozen batch. Core time includes native conversion and guards. Hook time also includes admission, rejected frames and dispatch. The estimates exclude time in CPython and external DSOs. Sampling resolution, timer overhead and short calls limit precision. A zero sample count for a module does not prove zero execution. Neither DSO residency nor Tier 3 telemetry isolates useful kernel instructions exactly.
* Compare first and last SHA-256 digests against stock. Polars uses its original row, key order, type and independent grouped `math.fsum` validation with absolute error at most 1e-12. Raw digest variation is preserved.

## Verification

| Linux CPython | Installed wheel, no Zig | Regression evidence |
| --- | --- | --- |
| 3.11.18 | Core, hook and statistics hit | 24 passed, 8 skipped, **13 failed** in the focused run |
| 3.12.14 | Core, hook and native workloads | **437 passed** in the full development-environment suite |
| 3.13.18 | Core, hook and statistics hit | 37 passed, 8 skipped |
| 3.14.10 | Core, hook and statistics hit | 37 passed, 8 skipped |
| 3.15.2 | Core, hook and statistics hit | 37 passed, 8 skipped |

Focused tests use the built wheel against portability, startup, integration and semantic-frontier tests with development tools available. Eight tests require 3.12 witnesses. All 13 outstanding failures are positive native-hit assertions in `test_semantic_frontier.py` under opt-in settings. CPython 3.11 lacks the function watchers used for generator admission and uses separate comprehension code objects. The static screen rejects these cases. Preserve fallback and keep those failures visible. The 3.13–3.15 normalization repairs account for closure setup, iterator placement and cleanup opcodes. These interpreters still use the conservative production gate.

* The 3.12 suite includes the 200-case semantic oracle, negative and mutation tests, reference and cache bounds, competing owners, custom import finders, failed imports, repeated installs, reinstall and parallel import tests. The [separate 960-case record-loop oracle](../../benchmarks/competitive/integration/differential.json) matched exact float bits and exception arguments including 59 exceptions. Native counts were 197, 190, 203 and 193 across its four functions.
* GCC ASan and UBSan passed 113 focused tests. The instrumented paths are the C core adapter, eval hook and JSON C++ bridge. The Zig object and vendored simdjson object were prebuilt. Leak detection was off. Forced portable C dispatch passed 54 tests. Both runs preceded the final three budget tests and used the final runtime.
* Zig 0.14.1 ReleaseSafe passed all 17 distinct unit tests across nine source modules. Transitive imports repeat several tests. The two modules with unresolved CPython and C adapter references need the shared core and libpython when run as test executables.
* The Linux Zig object had no direct undefined Python exception, type or singleton data references in the symbol audit. C shims access CPython data through the platform headers. The stable core uses Py_LIMITED_API 0x030B0000, while the hook uses minor-specific private frame adapters. The Windows build uses MSVC C11, Zig baseline MSVC COFF and compiler-rt for wide arithmetic. It links the core to the stable Python import library and the hook to the versioned library. The portable dispatch switch avoids GNU computed gotos and overflow intrinsics.
* No macOS or Windows host or MSVC linker was available. The Linux audit cannot verify Windows DLL imports or macOS loading. The existing 40 wheel combinations remain configured across 3.11–3.15, manylinux, musllinux, macOS and Windows, each on x64 and ARM64. This run covers Linux x86-64 locally. It does not certify other architectures, release-wheel repair, free-threading or subinterpreters.

## Reproduction

The evidence directory is `benchmarks/competitive/integration`. Run from the repository root in Bash. For the archived tables alone run `python benchmarks/competitive/integration/report.py` with the benchmark packages installed. The script checks case counts, complete blocks and parity before writing CSVs. To repeat the measurements use a disposable checkout so the original archives remain available. Select CPUs available on the host. Keep compiler and benchmark environments separate.

```bash
git fetch origin main research/generalized-execution-coverage research/semantic-optimization-frontier
git worktree add --detach /tmp/main bf30e41c7d1cb7ef9b7af7c3e783f667a4a8af5d
git worktree add --detach /tmp/gen 5475d1889ff505d9aafec62a6e41fc13be0557c0
git worktree add --detach /tmp/front a8cafa687822fbacb58158163f7d1ccdc693bce5
uv venv --python 3.12 /tmp/dev
source /tmp/dev/bin/activate
uv pip install -r benchmarks/competitive/coverage/requirements.txt
uv pip install setuptools wheel ziglang==0.14.1 pytest hypothesis toml haversine utm numpy
export CXX=g++ PYTEST_DISABLE_PLUGIN_AUTOLOAD=1
for tree in /tmp/main /tmp/gen /tmp/front .; do
    (cd "$tree" && python native/build_native.py)
done
python setup.py bdist_wheel
export PYTHONPATH="$PWD/src" EPONA_CACHE_DIR="$(mktemp -d)"
python -m pytest -ra --tb=short
python benchmarks/competitive/coverage/differential.py
bash benchmarks/competitive/coverage/sanitize.sh
d=benchmarks/competitive/integration
bash "$d/zig_tests.sh"
nm -u build/native/epona_core.o | grep -E 'PyExc_|_Type|_Py_.*Struct' || true
dest=$(mktemp -d)
cp -r src/epona "$dest/"
inc=$(python -c 'import sysconfig; print(sysconfig.get_path("include"))')
suffix=$(python -c 'import sysconfig; print(sysconfig.get_config_var("EXT_SUFFIX"))')
gcc -O3 -fPIC -shared -DEPONA_PORTABLE_OVM -I"$inc" native/eval_hook.c \
    build/native/{json_bridge,simdjson}.o -lstdc++ -ldl -lm -o "$dest/epona/_epona_hook$suffix"
PYTHONPATH="$dest" python -m pytest -ra tests/test_{object_vm,object_qualification,phase3_pipelines,semantic_frontier,integration_qualification}.py
unset PYTHONPATH EPONA_CACHE_DIR
uv venv --python 3.12 /tmp/bench
uv pip install --python /tmp/bench/bin/python -r benchmarks/competitive/coverage/requirements.txt dist/*.whl
gcc -O2 -fPIC -shared benchmarks/competitive/coverage/sample_pc.c -o /tmp/sample_pc.so
zigdir=$(python -c 'import pathlib, ziglang; print(pathlib.Path(ziglang.__file__).parent)')
export PATH=/tmp/bench/bin:/usr/local/bin:/usr/bin:/bin
unset ZIG
python -c 'import importlib.util,shutil; assert not importlib.util.find_spec("ziglang") and not shutil.which("zig")'
PYTHONPATH=/tmp/front/src python "$d/admission.py" > "$d/front_admission.jsonl"
python "$d/admission.py" > "$d/candidate_admission.jsonl"
measure() {
    local output=$1
    shift
    taskset -c 1 python "$d/qualify.py" "$@" | gzip -n > "$d/$output.jsonl.gz"
}
measure timing
measure diagnostic --diagnostic --blocks 1 --modes main gen front candidate
QUALIFY_SAMPLER=/tmp/sample_pc.so measure profiles --blocks 1 --modes main gen front candidate
measure follow --blocks 5 --modes stock candidate --only fin_rolling_max sci_spatial_2d ml_window_sum text_edit_distance text_dna_hamming
QUALIFY_STEADY=1 measure steady --modes stock main candidate --only settings service shipping rules batches packaging stocktake polars ethereum-eth-abi ethereum-keccak unsupported_ast_eval unsupported_float_strict
QUALIFY_STEADY=1 measure controls --modes main candidate --only jinja django_template ethereum-checksum ethereum-rlp graph_overlap_control prefix_sum fused_filter_map range_mins poly_mul chain_gas_prefix ml_kmeans_dists
OPENBLAS_NUM_THREADS=1 POLARS_MAX_THREADS=1 PYTHONHASHSEED=0 python "$d/repeat.py" > "$d/repeat.jsonl"
PATH="$zigdir:$PATH" measure withzig --blocks 1
python "$d/report.py"
```

For the initial negative results, install the wheel from `239667f` and repeat the timing and diagnostic commands under the names `initial` and `initial_diagnostic`. For other minor versions build each wheel from a clean copy with its own interpreter, setuptools, wheel and ziglang 0.14.1. Install into a fresh matching virtual environment and check `epona.CORE_AVAILABLE`, `epona.HOOK_AVAILABLE` and a positive `statistics._ss` hit from `statistics.stdev([1., 2., 3.] * 400)` after installation. In a matching development environment with the wheel installed, run the focused command below.

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -ra --tb=short \
    tests/test_{portability,startup_overhead,integration_qualification,semantic_frontier}.py
```
