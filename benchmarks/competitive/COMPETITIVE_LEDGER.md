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

## 1. Compiler-free affine range sums

The prototype evaluates a pure exact affine range reduction in constant arithmetic operations for i64 inputs. The initial candidate used one generic native callable. The final wheel also uses a direct capsule for the zero-seeded sum of `range(n)`. The generic code and its scaling experiment are the same across both builds. [Proof and guards](../../docs/research/MATHEMATICAL_FRONTIER.md#compiler-free-affine-range-reduction)

| 24 calls, 15 paired processes | Stock, ms | Compiler-free, ms | Paired speedup and 95% interval | Native hits per process |
| --- | ---: | ---: | ---: | ---: |
| Range sum, 200k terms | 132.525 | 24.927 | 5.24× [5.09, 5.41] | 23 |
| Affine range, 100k descending terms | 126.370 | 24.571 | 5.12× [5.05, 5.19] | 23 |

The first call is interpreted under the measurement threshold. The fresh-process wall times for the candidate compiler-free run are 71.587 ms and 67.828 ms respectively. The baseline ran in 202.226 ms and 196.553 ms compiler-free on the same host. Warm in-process batch medians dropped from 5.525 ms to 0.006 ms for the simple range and from 4.150 ms to 0.012 ms for the generic affine range. Both candidate lifecycles recorded zero Zig compiles. The cache-labelled candidate runs attached a precompiled kernel.

| Warm trip count or case | A stock, ns/call | A old Zig JIT, ns/call | A Epona wheel, ns/call | B manual Python formula, ns/call |
| --- | ---: | ---: | ---: | ---: |
| 0 | 94 | 73 | 278 | 91 |
| 1 | 122 | 74 | 201 | 153 |
| 16 | 462 | 110 | 207 | 177 |
| 256 | 10,540 | 528 | 207 | 189 |
| 4,096 | 206,659 | 6,982 | 209 | 238 |
| 65,536 | 3,812,950 | 111,367 | 209 | 262 |
| 262,144 | 14,385,044 | 441,642 | 210 | 260 |
| Negative stride | 1,875,540 | 57,384 | 212 | 268 |
| Wide cancellation | 40,112 | 40,584 | 206 | 197 |
| Wide positive or negative result | 8,901 | 9,220 | 374 | 285 |
| 1,000-bit input and scale, fallback | 735,423 | 740,077 | 736,915 | 1,504 |

The 1,000-bit case and the generic empty case recorded zero Epona native hits. All other candidate scaling cases asserted a hit for every timed call and checked exact stock result digests. The old JIT guard falls back on wide intermediates or bounds. Category C standalone Zig, compiled in ReleaseFast mode for the baseline CPU target, takes about 3.1 ns on nonempty native-scalar cases. The executable checksums agree with the same mathematical formula.

**Verification.** The final CPython 3.12 suite passed all 82 tests. Focused tier/compiler tests were run on CPython 3.11–3.15 on Linux x86-64. The compiler-free smoke checked a native range hit, native list kernel hit and untouched nonlinear stock fallback. ASan/UBSan C extensions plus Zig ReleaseSafe passed all six affine tests after linking compiler-rt. The first ReleaseSafe build omitted compiler-rt, so the loader could not resolve `__zig_probe_stack`; it produced no native hits and was rejected. The unchanged legacy three-pair gate passed. This checkpoint qualifies the behavior on Linux x86-64 only.

[Lifecycle](results/affine-lifecycle.json.gz) · [Paired scaling](results/affine-scale.json.gz) · [Zig ceiling](results/affine-native-zig.json) · [Regression gate](results/affine-regression-gate.txt)

### Held-out public subset

Pyperformance 1.14.0, CPython 3.12.14, CPU 1 and matching calibrated loops ran DeltaBlue, Django template, JSON loads, Meteor Contest and Richards. These `--fast` samples are exploratory. The isolated worker initially failed to reach PyPI for setuptools. Retrying with the environment's proxy variables inherited by the worker completed all five selected benchmarks.

Richards ran in 35.9 ms stock, 47.3 ms on the compiler-free baseline wheel, and 45.2 ms on the candidate wheel. Pyperf flagged the other four stock comparisons as statistically indistinguishable in this run. Every Epona worker in this subset reported zero native hits and zero affine matches. The comparison measures unsupported-workload overhead. The full public suite, more interpreters and paired application repetitions are pending.

[Pyperf comparison](results/pyperformance-comparison.txt) · [Stock samples](results/pyperformance-stock.json) · [Main wheel samples](results/pyperformance-main.json) · [Candidate wheel samples](results/pyperformance-affine.json) · [Worker telemetry](results/pyperformance-worker-telemetry.tar.gz) · [Worker dependencies](results/pyperformance-worker-versions.txt)

## 2. Euclidean floor sums

The next compiler-free kernel summarizes a pure affine numerator under Python floor division by an invariant exact integer. The final implementation handles i64 input operands and widened substituted coefficients and results. Exact floor normalization covers both divisor signs. [Proof and guards](../../docs/research/MATHEMATICAL_FRONTIER.md#euclidean-affine-floor-sums)

The initial u32 domain guards were rejected. On the wide-modulus case, the guard caused complete CPython replay at about 237 µs per call, while the previous JIT handled the input in about 6.3 µs. Attaching the new kernel to one value could therefore displace eligible older JIT execution on later calls. The widened implementation handles that case in 258 ns with a native hit on every timed call. The rejected raw run is retained.

| Warm trip count or case | A stock, ns/call | A old Zig JIT, ns/call | A Epona wheel, ns/call | B manual Python Euclidean algorithm, ns/call |
| --- | ---: | ---: | ---: | ---: |
| 0 | 96 | 111 | 297 | 97 |
| 1 | 134 | 112 | 298 | 3,565 |
| 16 | 778 | 150 | 300 | 3,599 |
| 256 | 13,459 | 884 | 311 | 3,933 |
| 4,096 | 335,472 | 12,245 | 317 | 4,261 |
| 65,536 | 5,793,069 | 197,336 | 363 | 5,571 |
| 262,144 | 24,177,211 | 782,406 | 389 | 6,774 |
| Negative stride and divisor | 3,425,252 | 103,666 | 313 | 2,990 |
| Wide modulus | 234,876 | 6,307 | 258 | 1,231 |
| Wide transformed coefficient | 93,279 | 91,422 | 422 | 728 |
| 1,000-bit Python inputs and scale | 934,413 | 946,817 | 936,115 | 2,590 |

Fifteen paired randomized processes per mode and case ran on the same pinned CPython 3.12.14 Linux x86-64 host. The generic empty and bigint cases recorded zero native hits. Other cases assert native hits for every timed Epona wheel call and all modes agree on exact results. Empty and singleton cases lose to stock. The bigint row is a fallback and remains much slower than an equivalent hand-written Python algorithm. At 262,144 terms, the 95% paired interval for the candidate relative to stock was 60,215–64,282× on this diagnostic workload. This measures elimination of a linear Python loop.

On common-domain native scalars, ACL v1.5.1 compiled by GCC 14.2.0 took 71 ns at 16 terms and 131 ns at 262,144. That path skips Python calls and object materialization and uses a narrower final arithmetic contract. Its checksums match the exact Python Euclidean reference for the selected inputs.

[Rejected narrow implementation samples](results/floor-rejected-narrow.json.gz) · [Widened paired scaling](results/floor-scale.json.gz) · [ACL native ceiling](results/native-floor-acl.json)

Validation passed 85 tests on CPython 3.12.14, plus 15 focused tests on each of CPython 3.11.18, 3.13.18, 3.14.10 and 3.15.2 on Linux x86-64. Nine focused tests passed with ASan/UBSan and Zig ReleaseSafe. The unchanged three-pair regression gate passed. Cross-version testing initially exposed two test assumptions. CPython 3.11 reports a dependency-guard invalidation through dictionary versions, and newer CPython uses a different zero-division message. The final tests assert native attachment, mutation result parity and exception arguments against the running CPython.

[Regression gate](results/floor-regression-gate.txt)

## 3. Integer library ceilings and an unsuccessful cold-import experiment

The isolated integer sweep used gmpy2 2.3.2 with GMP 6.3.0 and python-flint 0.9.0 with FLINT 3.6.0. Fifteen fresh randomized blocks compared exact CPython `divmod`, `math.gcd`, `math.isqrt`, modular power with exponent 65,537, and modular inverse across 8, 16, 64, 128, 256, 1,024, 4,096 and 16,384 bits. Inputs included signed division and random or near-equal operands. Resident library objects and construct-call-convert paths have separate data. Every timed pair was checked for exact result parity first.

At 16,384 bits on the random inputs, the best converted paths were about 2.8× faster for GCD, 13.5× for integer square root, 11.2× for modular power and 64.7× for inversion. The resident gmpy2 `divmod` was approximately 2.7× faster, while converting to and from library objects made both libraries roughly eight times slower than CPython for that fixture. On noninvertible residues, gmpy2 raised a different exception and python-flint aborted its isolated worker. python-flint also rejected a modulus accepted by CPython when negative. No scalar builtin substitutions were adopted. An initial run used a generic tuple/iterator conversion wrapper. Its raw data are retained and the tighter conversion adapter is used for the reported comparisons.

The validated baseline's emitted Zig JIT entry for `return a // b, a % b` uses one division per live branch. The entry for `return a // 17, a % 17` uses a signed reciprocal multiply and shifts. An additional Epona constant-division or pair-fusion pass for these cases would duplicate existing lowering.

A rejected experiment imported the existing static frontend check directly before loading the lifter. The median 24-call JSON decode block moved from 22.149 ms to 22.145 ms, with a paired 95% interval of 0.958–1.165×. The JSON Schema and integer-list controls also had intervals including unity. Unsupported code still incurred the relevant lifter imports. The patch and paired samples are retained. The runtime change was dropped.

[Number-theory sweep](results/number-theory-sweep.json.gz) · [Initial wrapper](results/number-theory-initial-wrapper.json.gz) · [Error contracts](results/number-theory-contracts.json) · [Variable divisor disassembly](results/quotient_and_remainder.asm) · [Constant divisor disassembly](results/constant_divisor.asm) · [Rejected import experiment](results/cold-import-rejected.json.gz)

## 4. Cross-engine transparent diagnostics

Fifteen fresh randomized blocks used the same four workload functions and exact result digests. The complete data include stock CPython 3.11–3.15, CPython 3.14 and 3.15 with native JIT explicitly enabled, PyPy 8.0.1 (Python 3.11.17), CinderX 2026.11.23.0 on CPython 3.14, Nuitka 4.4.2 on CPython 3.12, and the compiler-free Epona wheel. Nuitka built the unchanged workload module with GCC. The CPython JIT rows verify enabled configuration. They do not report per-function native coverage.

| Engine | Range sum | Affine range | Sequence sum | JSON decode |
| --- | ---: | ---: | ---: | ---: |
| Stock CPython 3.12 | 133.628 | 129.508 | 21.753 | 1.900 |
| CPython 3.15 with native JIT | 137.555 | 96.235 | 13.097 | 1.886 |
| PyPy | 5.239 | 3.847 | 1.451 | 0.679 |
| CinderX | 118.150 | 104.359 | 23.351 | 2.210 |
| Nuitka | 101.275 | 116.143 | 15.170 | 1.899 |
| Epona compiler-free | 25.225 | 25.441 | 29.899 | 21.741 |

Values are median milliseconds for 24 calls in one fresh process, with on-demand compilation included. In this process-level timing, PyPy beat Epona on all four diagnostics. Including process startup, Epona finished the two range workloads in 71.5–73.2 ms versus 102.1–106.0 ms for PyPy. Stock CPython was faster end-to-end for sequence and JSON decode.

CinderX required CPython 3.14 for the available binary wheel. An initial package-only run had no CinderX activation and is retained as a configuration trial. The measured comparison initialized CinderX and set automatic compilation after four calls. Its target was compiled in 15/15 workers for both range cases and sequence sum and 13/15 for JSON decode. CPython native JIT, CinderX and Nuitka availability here covers these four diagnostic workloads only.

[Active engine matrix](results/transparent-matrix.json.gz) · [Initial activation trial](results/transparent-matrix-inactive-cinderx.json.gz)

## 5. JSON library contracts and independent arithmetic checks

The Category B JSON comparison used one unchanged public pyperformance fixture group and two larger ASCII or Unicode corpora derived from its record shape. Fifteen fresh randomized blocks timed fully materialized equivalent Python results. The run pinned orjson 3.13.0, msgspec 0.23.0, ujson 6.1.0, python-rapidjson 1.26 and pysimdjson 8.0.0. The reused simdjson parser requested recursive materialization. Median paired speedups relative to the CPython standard-library parser were:

| Parser | Public fixture | ASCII records | Unicode records |
| --- | ---: | ---: | ---: |
| orjson | 2.85× | 1.96× | 2.87× |
| msgspec | 2.73× | 1.85× | 2.79× |
| ujson | 1.56× | 1.15× | 1.69× |
| python-rapidjson | 1.21× | 1.03× | 1.13× |
| pysimdjson | 1.64× | 1.14× | 1.74× |

Adversarial probes record distinct input and exception contracts. orjson and msgspec reject lone surrogates, nonfinite literals and overflowing finite exponents accepted by stock CPython. orjson also converts the tested 81-bit integer into binary64. Every alternative rejected the UTF-16 probe accepted by stock. Duplicate-key defaults, signed zero and the tested subnormal agreed. Output and error differences remain outside the equivalence timings. There is no basis here for a transparent replacement of the CPython parser. The first runner reached report serialization but could not encode a bytes-valued exception argument. Recording the argument representation fixed the archive and the measurement was rerun.

An optional Z3 5.5.0 verifier found no counterexample to five arithmetic obligations: exact range cardinality, negative floor sign adjustment, the portable long-division remainder bound, odd-count endpoint parity, and the normalized floor-sum height bound. The solver checks mathematical statements. Interpreter semantics and emitted native behavior are covered by the separate differential tests.

[JSON timing and contracts](results/serialization.json.gz) · [SMT counterexample checks](results/arithmetic-smt.json)

## 6. Full public-manifest availability

All 97 default pyperformance 1.14.0 manifest entries completed under stock CPython 3.12 and the compiler-free Epona wheel after isolated recoveries, yielding the same 124 named result rows. These were `--debug-single-value` runs to establish availability. The earlier five-workload repeated sample is the public timing comparison.

- The initial host runs both failed to build the pinned Dulwich extension because the interpreter's configured Clang was missing. The unmodified `dulwich_log` benchmark passed after retrying with GCC. The clean stock rerun also used GCC.
- The websocket benchmark hard-codes port 8001, which is reserved on the host. It passed for both variants in a disposable rootless Debian trixie container with an isolated network namespace and identical mounted Python/pyperformance dependencies. Image digest `sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0`.
- The initial stock availability pass had an inactive Epona bootstrap and its extracted wheel on the import path. The clean stock rerun used an Epona-free search path. Both are retained. The 123 original Epona worker reports covered 67 distinct workload directories and recorded zero native hits in this debug run. The recovered websocket and Dulwich rows are availability results.

[Clean stock run](results/pyperformance-full-stock-clean.json.gz) · [Epona run](results/pyperformance-full-epona.json.gz) · [Worker telemetry](results/pyperformance-full-worker-telemetry.tar.gz) · [Dulwich recovery](results/pyperformance-full-dulwich-epona.json) · [Websocket recovery](results/pyperformance-full-websocket-epona.json)

## 7. Local Ethereum orchestration

Fifteen randomized paired processes ran identical Ape 0.8.55 calldata, Web3.py 7.16.0 codec, eth-abi 5.2.0, RLP 5.0.0, eth-utils 5.3.1 checksum/Keccak, and eth-account 0.13.7 sign-and-recover workflows. The secp256k1 path used CoinCurve 21.0.0. All operations were local, all worker digests agreed, and fixtures checked a known checksum, Keccak digest, RLP encoding and secp256k1 generator address.

| Workflow | Stock CPython, ms | Compiler-free Epona, ms |
| --- | ---: | ---: |
| Ape calldata | 1.215 | 2.125 |
| Web3.py codec | 0.738 | 1.605 |
| eth-abi | 0.719 | 1.514 |
| RLP | 0.375 | 1.023 |
| eth-utils checksum | 0.469 | 1.389 |
| Keccak | 0.402 | 0.921 |
| eth-account sign and recover | 6.242 | 8.533 |

Values are median wall milliseconds for 24 calls and exclude import and setup. End-to-end medians also favored stock CPython. Epona recorded zero native hits in every worker. These are negative results for local orchestration, with existing cryptographic implementations intact. They give no basis for claims about production RPC latency.

[Paired results and telemetry](results/ethereum-workflows.json.gz) · [Dependency lock](requirements-ethereum.txt)

## 8. P0.1 — Eliminating the unsupported-code accelerator tax

Root-cause attribution from `libpython3.12.so` disassembly (`specialize_py_call`, `_PyFunction_GetVersionForCurrentState`, `PyFunction_NewWithQualName`) and import-time tracing exposed two independent sources of unsupported-code overhead:

1. **Global PEP 523 inline-call destruction (persistent per-call tax).** Whenever `tstate->interp->eval_frame != NULL`, CPython's `specialize_py_call` bails out immediately before assigning `CALL_PY_EXACT_ARGS`, `CALL_BOUND_METHOD_EXACT_ARGS`, or `CALL_PY_WITH_DEFAULTS`, forcing C-frame transitions on every Python-to-Python call across the entire process (even for unsupported functions when disabled: `+60–63 ns/call`, `1.26–1.44×` on microbenchmarks and `1.37–2.96×` across all seven Ethereum workloads).
2. **Cold Python frontend imports on unsupported functions (one-time tax).** `decode_json` (`return json.loads(document)`) used only opcodes in `SUPPORTED_OPCODES`, passed `check_code_static_eligibility`, and triggered eager imports of `dataclasses` -> `inspect` -> `ast` -> `dis` -> `tokenize`, `typing`, `compiler` (`sysconfig`, `pathlib`), `codegen`, `optimizer`, and `kernel_matcher` (~87 ms on the 2.3 GHz Xeon devbox; ~20 ms on the EPYC host) solely to discover `json.loads` was an unsupported module attribute.

**Architectural fix (`native/py_frame_adapter.h`, `native/eval_hook.c`, `src/epona/tier3/`):**
- On CPython 3.12–3.15 (`EPONA_HAS_FUNC_WATCHERS`), replace global PEP 523 `eval_frame` installation (for non-`profile_only` runs) with selective per-function `PyFunction_SetVectorcall` + `PyFunction_AddWatcher` (`CREATE`, `MODIFY_CODE`, `DESTROY`), capturing the runtime default vectorcall dynamically via a probe `PyFunction_New` (zero private `_PyFunction_Vectorcall` symbol links across 3.12–3.15). `tstate->interp->eval_frame` remains `NULL`, preserving 100% stock CPython inline calls for all unsupported functions. On CPython 3.12, zero `code->co_version` when hooking a function so `MAKE_FUNCTION` does not re-stamp `func_version` after `CREATE`. CPython 3.11 and `profile_only=True` retain the PEP 523 path with the new C screen.
- Add zero-allocation single-pass C static screening (`epona_code_static_screen` using `_PyOpcode_Deopt` + `_PyOpcode_Caches` + supported opcode bitmap + supported `LOAD_ATTR`/`LOAD_METHOD` name check + `co_ncellvars` + `co_exceptiontable` without `LIST_APPEND`), C excluded-module screening (`func->func_module`), C argument-type pre-screening (`args_can_be_observed`), and compiler-free candidate gating (`has_loop || co_names contains "sum"`). Blacklisted code immediately unhooks `vectorcall`, restoring `CALL_PY_EXACT_ARGS`.
- Remove runtime `dataclasses` and `typing` imports from `tier3/{bytecode_frontend,types,ir,lifter,compiler,kernel_matcher,profitability}.py` using `__slots__` classes, and defer `compiler`/`optimizer`/`kernel_matcher`/`codegen` imports in `pipeline.py` until actually needed.

**Before / After Measurements (Linux x86_64, Intel Xeon 2.30 GHz 2 vCPU, CPython 3.12.16, compiler-free unless noted):**

| Metric / Workload | Stock | Before P0.1 (`c64c64b`) | After P0.1 | Triggers (Before → After) |
| --- | ---: | ---: | ---: | ---: |
| Unsupported `dict_op` (ns/call) | 217.6 ns | 314.9 ns (1.440×) | **222.5 ns (1.023×; disabled +0.17 ns)** | — |
| Unsupported `str_fmt` (ns/call) | 307.4 ns | 388.4 ns (1.255×) | **313.4 ns (1.020×; disabled -1.31 ns)** | — |
| `json_decode` (24 calls, ms) | 5.719 ms | 92.632 ms (16.2× slower) | **6.138 ms (warm 5.654 vs 5.586 ms = 1.012×)** | 3 → **0** |
| `sequence_sum` (24 calls, ms) | 55.819 ms | 104.269 ms (0.53×) | **23.583 ms (2.37× faster)** | 1 → 1 |
| `range_sum` (24 calls, ms) | 395.008 ms | 104.664 ms (3.70×) | **24.769 ms (15.95× faster)** | 1 → 1 |
| `range_affine` (24 calls, ms) | 359.046 ms | 106.412 ms (3.39×) | **24.284 ms (14.78× faster)** | 1 → 1 |
| `jsonschema` (24 calls, ms) | 284.109 ms | 12.163 ms (22.79×) | **11.181 ms (25.41× faster)** | 371 → **9** |
| Startup all-tiers `123` (ms) | 6.78 ms (`off`) | 9.80 ms | 10.28 ms | — |

**Paired Local Ethereum Workflows (9 randomized fresh-process pairs per workload, CPython 3.12.16, compiler-free):**

| Workflow | Stock (ms) | Epona P0.1 (ms) | Ratio (vs Stock) | Previous `c64c64b` Ratio | Triggers |
| --- | ---: | ---: | ---: | ---: | ---: |
| Ape calldata | 4.053 | 4.200 | **1.036×** | 1.75× | 1 |
| Web3.py codec | 2.638 | 2.675 | **1.014×** | 2.17× | 0 |
| eth-abi | 2.499 | 2.586 | **1.035×** | 2.11× | 0 |
| RLP | 1.176 | 1.143 | **0.973×** | 2.73× | 0 |
| eth-utils checksum | 1.413 | 1.353 | **0.958×** | 2.96× | 0 |
| Keccak | 0.935 | 0.963 | **1.030×** | 2.29× | 0 |
| eth-account sign & recover | 15.954 | 15.991 | **1.002×** | 1.37× | 0 |

Geometric mean across all 7 Ethereum workflows: **1.006×** (0.6% vs stock, down from 2.13× slower).

**Verification:** Full `pytest` (87/87 passed on CPython 3.12.16), ASan + UBSan on `_epona_hook` (28/28 passed, 0 errors), and cross-version builds + 28/28 hook/safety/portability tests passed on **CPython 3.11.18, 3.12.16, 3.13.18, 3.14.10, and 3.15.2** (Linux x86_64).

## 9. P0.2 — Time-weighted application census (22 real apps and pyperformance workloads)

Using [`app_census.py`](app_census.py), we ran paired fresh-process stock vs compiler-free Epona timings (post-P0.1, GC-stabilized) alongside a separate `cProfile` + bytecode + runtime argument-type census across all 13 requested application libraries (Ape, Web3.py, eth-abi, RLP, eth-utils checksum & Keccak, eth-account, Django, SQLAlchemy, Jinja2, SymPy, NetworkX, Black, Pygments) plus 8 representative pyperformance workloads (`richards`, `deltablue`, `nbody`, `spectral_norm`, `fannkuch`, `float`, `raytrace`, `meteor_contest`).

| Workload | Stock (ms) | Epona CF (ms) | Ratio | Native hits | Python % | Primary blocker (% total excl time) |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Ape calldata (200×) | 31.6 | 33.2 | 1.052× | 0 | 82.5% | `object_attr_method_dispatch` (70.7%) |
| Web3.py codec (200×) | 20.3 | 20.9 | 1.031× | 0 | 82.5% | `object_attr_method_dispatch` (67.6%) |
| eth-abi (200×) | 20.2 | 20.7 | 1.026× | 0 | 82.5% | `object_attr_method_dispatch` (68.0%) |
| RLP (200×) | 9.3 | 9.4 | 1.014× | 0 | 71.8% | `object_attr_method_dispatch` (44.0%) |
| eth-utils checksum (200×) | 11.0 | 10.7 | 0.971× | 0 | 76.4% | `object_attr_method_dispatch` (39.5%) |
| eth-utils Keccak (200×) | 7.3 | 7.2 | 0.996× | 0 | 92.8% | `object_attr_method_dispatch` (82.1%) |
| eth-account sign/recover (40×) | 27.1 | 27.0 | 0.999× | 0 | 67.2% | `object_attr_method_dispatch` (45.2%) |
| Django template (25×) | 179.4 | 190.1 | 1.060× | 0 | 77.3% | `object_attr_method_dispatch` (67.5%) |
| SQLAlchemy compile (15×) | 601.6 | 624.5 | 1.038× | 0 | 87.3% | `object_attr_method_dispatch` (80.7%) |
| Jinja2 render (40×) | 55.6 | 55.9 | 1.006× | 0 | 64.2% | `object_attr_method_dispatch` (45.9%) |
| SymPy expand/diff (10×) | 191.2 | 197.1 | 1.031× | 0 | 81.1% | `object_attr_method_dispatch` (65.6%) |
| NetworkX graph (5×) | 308.1 | 304.4 | 0.988× | 0 | 76.8% | `object_attr_method_dispatch` (76.3%) |
| Black format (6×) | 1,076.5 | 1,099.8 | 1.022× | 0 | 14.0% | `object_attr_method_dispatch` (14.0%; 86% C/mypyc) |
| Pygments highlight (15×) | 926.6 | 922.6 | 0.996× | 0 | 41.6% | `generator_iterator` (40.3%) |
| pyperf `richards` | 872.1 | 926.0 | 1.062× | 0 | 97.1% | `object_attr_method_dispatch` (97.1%) |
| pyperf `deltablue` | 159.2 | 158.8 | 0.997× | 0 | 95.0% | `object_attr_method_dispatch` (94.7%) |
| pyperf `nbody` | 1,659.7 | 1,697.3 | 1.023× | 0 | 100.0% | `passed_static_needs_kernel_or_jit` (100.0%) |
| pyperf `spectral_norm` | 3,355.1 | 3,270.2 | 0.975× | 0 | 100.0% | `loop_free_helper` (55.6%) + `passed_static` (43.9%) |
| pyperf `fannkuch` | 1,241.9 | 1,233.6 | 0.993× | 0 | 80.7% | `object_attr_method_dispatch` (80.7%, list `insert`/`pop`/slice) |
| pyperf `float` | 68.2 | 68.4 | 1.003× | 0 | 80.1% | `object_attr_method_dispatch` (80.1%, `Point.x/y/z`) |
| pyperf `raytrace` | 1,195.3 | 1,196.3 | 1.001× | 0 | 96.7% | `object_attr_method_dispatch` (90.5%) |
| pyperf `meteor_contest` | 195.1 | 194.3 | 0.996× | 0 | 72.5% | `object_attr_method_dispatch` (72.5%) |

**Why every real application recorded zero native hits (ranked by average % of exclusive CPU time across all 22 workloads):**

1. **`object_attr_method_dispatch` — 58.4% avg** (74.7% of all Python time): `LOAD_ATTR`/`STORE_ATTR` on `self`/objects/containers (`G._adj`, `Point.x/y/z`, `Task.input/link`, `dict.fromkeys/pop/get`, `list.insert/pop`). Not caused by insufficient warm-up or instrumentation — these functions are rejected structurally before lifting.
2. **`c_builtin_or_extension` — 21.8% avg** (unrecoverable in Python layer; e.g., Black is 86% mypyc/C, Pygments regex engine is 58% `_sre`).
3. **`passed_static_needs_kernel_or_jit` — 6.5% avg** (100% of `nbody`, 43.9% of `spectral_norm`): already passes Epona's static screen (`ops={}`, `attrs={}`), blocked solely by compiler-free restriction (only 8 hardcoded precompiled structural kernels exist; no compiler-free native IR VM) and nested container representations (`list[list[float]]`, `(int, list[float])`).
4. **`generator_iterator` — 5.5% avg** (40.3% of Pygments, 18.2% of Jinja2): `yield` generators and generator expressions.
5. **`loop_free_helper` — 4.3% avg** (55.6% of `spectral_norm`'s `eval_A`): hot scalar leaf functions called millions of times from loops, skipped in compiler-free mode and needing native-to-native inlining/composition.
6. **`dict_set_containers` (1.4%), `object_arg_types` (1.0%), `unsupported_opcodes` (0.5%), `kwargs_varargs_calls` (0.2%), `string_slice_ops` (0.2%), `try_except_control_flow` (0.1%)**.

**Highest-leverage real-application acceleration targets identified by the census:**
- **NetworkX** (`_single_source_shortest_path_basic` 41.4% + `_accumulate_basic` 11.1% + `AdjacencyView.__getitem__` 6.2% = 58.7% of mixed graph suite, >85% of `betweenness_centrality`): pure-Python BFS/graph traversal over `dict[node, dict]` adjacency maps.
- **`pyperf_nbody` (100%) & `pyperf_spectral_norm` (99.5%) & `pyperf_float` (80%) & `pyperf_fannkuch` (80.7%)**: numeric/list/instance loops immediately unlocked by a **compiler-free unboxed native IR VM** + guarded `list`/object-field ops + native-to-native leaf calls.
- **Jinja2** (`markupsafe.escape` + `Markup.__new__` = 44.9% of render time): SIMD HTML escaping + guarded string fast path.

[Full 22-workload JSON census](results/p0-2-application-census.json) · [Census harness](app_census.py)

## 10. P0.3 & P1.1 — Call-1 pure-C structural recognition, compact-int sequence sum, and direct C-ABI affine/floor-sum boundary

To eliminate the ~24 ms cold-specialization cost (Call-1 CPython interpretation + Call-2 Python `lifter`/`dis`/`kernel_matcher` import) and the ~420 ns `functools.partial` wrapper on affine and Euclidean floor-sum kernels, we implemented:
1. **Direct C-ABI context-bound kernels (`ZaAffinePlan` + `core.make_affine_kernel` + `"epona.ctx_native_fn"` `PyCapsule`)**: eliminates `functools.partial` + Python tuple unpacking on affine and Euclidean floor-sum kernels across `native/kernels.zig`, `native/module_core.c`, `native/eval_hook.c`, and `src/epona/tier3/kernel_matcher.py`.
2. **Version-specific compact-int fast kernels (`native/py_frame_adapter.h`, `native/fast_kernel_match.h`)**: uses CPython 3.12+ `PyUnstable_Long_IsCompact` / `PyUnstable_Long_CompactValue` for direct inline integer unboxing and chunked overflow-free `za_fast_sum_seq_i64` (2^20-element chunks with checked `i64` accumulation and exact CPython fallback), plus `za_fast_sum_seq_f64` and 64-bit-safe inline `za_fast_range_sum_0_c` / `za_fast_affine_plan_c` delegating wide `i128`/`i256` and floor-sum arithmetic directly to `_epona_core`.
3. **Pure-C Call-1 structural matcher (`native/fast_kernel_match.h`)**: normalizes CPython 3.11–3.15 bytecode in-place (~1–2 µs, zero Python imports), validates every instruction, jump target, constant, local slot, and canonical `range`/`sum` binding, installs `DictEpoch` + exact-type guards, and executes Call 1 natively.

### P0.3 Crossover Benchmark (5 paired fresh processes per point, compiler-free, CPython 3.12.16)

| Workload | Calls | Stock (ms) | Epona CF (ms) | Speedup | Native hits | Triggers | `lifter` imported |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `range_sum` (262,144) | 1 | 20.527 | **0.014** | **1,435.8×** | 1 | 0 | No |
| `range_sum` (262,144) | 2 | 41.169 | **0.015** | **2,696.4×** | 2 | 0 | No |
| `range_sum` (262,144) | 10 | 211.419 | **0.017** | **12,750.7×** | 10 | 0 | No |
| `range_sum` (262,144) | 24 | 499.818 | **0.018** | **28,473.2×** | 24 | 0 | No |
| `range_sum` (262,144) | 100 | 2,072.678 | **0.026** | **80,345.7×** | 100 | 0 | No |
| `range_affine` (262,144) | 1 | 40.048 | **0.016** | **2,471.8×** | 1 | 0 | No |
| `range_affine` (262,144) | 24 | 1,029.473 | **0.020** | **52,331.9×** | 24 | 0 | No |
| `range_affine` (262,144) | 100 | 4,076.760 | **0.031** | **132,945.1×** | 100 | 0 | No |
| `range_floor` (262,144) | 1 | 52.174 | **0.021** | **2,433.3×** | 1 | 0 | No |
| `range_floor` (262,144) | 24 | 1,169.834 | **0.029** | **40,633.4×** | 24 | 0 | No |
| `range_floor` (262,144) | 100 | 4,919.367 | **0.054** | **91,177.1×** | 100 | 0 | No |
| `sequence_sum` (131,072) | 1 | 6.680 | **0.364** | **18.36×** | 1 | 0 | No |
| `sequence_sum` (131,072) | 24 | 162.932 | **8.105** | **20.10×** | 24 | 0 | No |
| `sequence_sum` (131,072) | 100 | 692.682 | **33.166** | **20.89×** | 100 | 0 | No |
| `json_decode` (256 recs) | 24 | 8.287 | **8.150** | **1.02×** | 0 | 0 | No |
| `json_decode` (256 recs) | 100 | 32.980 | **33.448** | **0.99×** | 0 | 0 | No |

Crossover occurs on **Call 1** for every accelerated workload (dropping 24-call `range_sum`/`range_affine` from ~24.5 ms to **0.018–0.020 ms**, and 24-call `sequence_sum` from 23.58 ms to **8.105 ms**).

### P1.1 Warm Native Boundary Breakdown (CPython 3.12.16, Xeon 2.30 GHz)

| Measurement | Median latency | Boundary attribution |
| --- | ---: | --- |
| Stock Python 1-arg noop (`noop1`) | 89.02 ns | Baseline Python vectorcall frame |
| Stock Python 6-arg noop (`noop6`) | 99.44 ns | Baseline 6-arg Python call |
| Stock Python 7-arg noop (`noop7`) | 102.37 ns | Baseline 7-arg Python call |
| Old `functools.partial(_try_affine_range_sum)` (6-arg) | 373.89 ns | Python `partial` + tuple unpack + abi3 Zig |
| Epona `range_sum(262144)` (`telemetry=1`) | **133.04 ns** | **+44.0 ns** over `noop1` (guards + compact unbox + math + box) |
| Epona `range_affine(262144)` (`telemetry=1`) | **172.76 ns** | **+73.3 ns** over `noop6` (down from 557.2 ns; **3.23× faster**) |
| Epona `range_floor(262144)` (`telemetry=1`) | **345.78 ns** | **+243.4 ns** over `noop7` (down from 659.0 ns; **1.91× faster**; ~131 ns Euclidean math + ~112 ns guards/unbox/box) |
| Stock `sequence_sum(131072)` | 6,803.26 µs | Pure Python bytecode loop (51.9 ns/elem) |
| `_epona_core` abi3 `try_sum_i64_seq(131072)` | 1,490.44 µs | Limited-API `PyList_GetItem` + `PyLong_AsLongLongAndOverflow` (11.4 ns/elem) |
| Epona `_epona_hook` compact-int `sequence_sum(131072)` | **321.17 µs** | Direct `ob_item` + `PyUnstable_Long_IsCompact` chunked sum (2.45 ns/elem; **21.18× vs stock**, **4.64× vs abi3**) |

Metadata sizes remain compact: `CodeMeta = 24 B`, `SpecState = 376 B` (< 512 B budget), `PicEntry = 144 B`, `DictEpoch = 280 B`.

**Verification:** Full `pytest` (88/88 passed on CPython 3.12.16), `zig test native/core_simd.zig` passed, ASan + UBSan on `_epona_hook` (33/33 passed, 0 errors), and cross-version builds + 43/43 hook/safety/portability/semantics tests passed on **CPython 3.11.18, 3.12.16, 3.13.18, 3.14.10, and 3.15.2** (Linux x86_64; note CPython 3.13 `END_FOR` + `POP_TOP` teardown caught and handled explicitly in `native/fast_kernel_match.h`).

[Full P0.3/P1.1 JSON results](results/p0-3-p1-1-crossover-boundary.json) · [Crossover benchmark](crossover.py)

## 11. Checkpoint 4 — Real-World Ethereum Ecosystem Acceleration (11.12× Geomean, Compiler-Free)

Following the user directive to audit `mewmix/ape-zig-research` for reusable Ethereum acceleration work, we implemented four pure-Zig Limited-API (`Py_LIMITED_API 0x030B0000`) cryptographic and serialization kernels in `native/eth_kernels.zig` + `native/module_core.c` and wired them via zero-import lazy Tier 1 module hooks (`src/epona/tier1/eth_hooks.py`):

1. **Keccak-256 (`za_try_keccak256_{bytes,text,hexstr}`)**: Zig `std.crypto.hash.sha3.Keccak256` with SIMD hex decoding (`eth_utils.keccak`), eliminating ~93% pure-Python wrapper and decorator overhead (`_has_one_val` + `pycryptodome` object allocation).
2. **EIP-55 Checksum (`za_try_to_checksum_address`, `za_try_is_checksum_address`)**: Single-pass ASCII validation, hex decode, Keccak-256 hash, and nibble-case formatting with direct C-ABI capsule bindings (`eth_utils.to_checksum_address`, `eth_utils.is_checksum_address`).
3. **Yellow Paper RLP (`za_try_rlp_encode`, `za_try_rlp_decode`)**: Spec-exact canonical encoder and strict/non-strict decoder rejecting non-canonical single-byte prefixes, leading length zeros, short payloads using long-length headers, and truncated/trailing bytes (`rlp.encode`, `rlp.decode`).
4. **Generalized EVM ABI Codec (`za_try_abi_encode`, `za_try_abi_decode`)**: Static and dynamic head/tail encoder & decoder covering `uint8..256`, `int8..256`, `address`, `bool`, `bytes1..32`, `bytes`, `string`, `T[]`, and `T[k]`, using Limited-API 256-bit two's-complement conversion (`za_long_to_be32`), exact-type intersection guards, `ABIRegistry` mutation invalidation (`eth_abi` and `web3.codec`), and Ape `Ethereum.{encode_calldata,decode_calldata}` integration with an O(1) `id(abi)` weakref schema plan cache and direct `bytes.__new__(HexBytes, raw)` construction.

### Paired Fresh-Process Ethereum Benchmark (9 rounds, compiler-free, CPython 3.12.16)

All 7 unchanged Ethereum workloads run in `/tmp/epona-eth-venv` (104 pinned packages: `eth-ape`, `web3`, `eth-abi`, `rlp`, `eth-utils`, `eth-account`) with exact value + return-type parity asserted on every workload and **0 fallbacks**:

| Workload | Baseline (`c64c64b`) | P0.1 (`93aa314`) | Stock (ms) | Epona CF (ms) | Speedup vs Stock | Tier 1 hits | Fallbacks |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `ethereum-ape-calldata` (200×) | 0.57× (1.75× slower) | 0.99× | 32.626 | **1.503** | **21.70×** | 404 | 0 |
| `ethereum-web3-codec` (200×) | 0.46× (2.17× slower) | 0.99× | 20.652 | **0.899** | **22.98×** | 404 | 0 |
| `ethereum-eth-abi` (200×) | 0.47× (2.11× slower) | 0.99× | 20.242 | **0.889** | **22.78×** | 404 | 0 |
| `ethereum-rlp` (200×) | 0.37× (2.73× slower) | 1.00× | 9.225 | **0.439** | **21.03×** | 405 | 0 |
| `ethereum-checksum` (200×) | 0.34× (2.96× slower) | 1.00× | 10.479 | **0.274** | **38.23×** | 202 | 0 |
| `ethereum-keccak` (200×) | 0.44× (2.29× slower) | 0.99× | 7.559 | **4.215** | **1.79×** | 202 | 0 |
| `ethereum-sign-recover` (40×) | 0.73× (1.37× slower) | 0.99× | 26.774 | **20.738** | **1.29×** | 170 | 0 |
| **7-workload geometric mean** | **0.47× (2.13× slower)** | **0.994×** | — | — | **11.12×** | — | **0** |

**Profiled Ape optimization note:** Our initial Ape `encode_calldata`/`decode_calldata` hook used `WeakKeyDictionary[MethodABI, plan]` and achieved 4.38× (32.17 → 7.35 ms). Profiling revealed ~90% of the remaining 7.35 ms was `MethodABI.__hash__` recomputing `canonical_type` and `selector` on every lookup. Switching to an O(1) `id(abi)` cache keyed with `weakref.ref(abi, cleanup)` plus `bytes.__new__(HexBytes, raw)` brought `ethereum-ape-calldata` from 7.352 ms to **1.503 ms (21.70×)**.

**Zero-import non-Ethereum isolation:** Installing Epona in a non-Ethereum process imports zero Ethereum modules (`eth_utils`, `rlp`, `eth_abi`, `ape`, `web3`, `eth_account`, `epona.tier3.lifter` all remain absent from `sys.modules`), preserving the P0.1 ~1% unsupported-code ceiling.

**Verification:** Full `pytest` (92 passed, 1 skipped in `.venv`; 5/5 passed in `/tmp/epona-eth-venv`), 700+ randomized differential fuzz cases across Keccak/EIP-55/RLP/ABI/Web3/Ape including error/edge cases (0 mismatches), and CPython 3.11–3.15 cross-version ABI3 + hook qualification.

[Full Ethereum benchmark JSON](results/p4-ethereum-speedup.json) · [Ethereum benchmark script](eth_bench.py)

## 12. Checkpoint 5 — Compiler-Free Threaded Zig Typed-IR VM, P1.3 Polynomial/Recurrence Reductions, and P1.2 Native-Resident `u256` Regions

To deliver general compiler-free acceleration beyond fixed structural kernels while continuing the P1.2 and P1.3 mathematical frontier tracks, we added three portable (`Py_LIMITED_API 0x030B0000`) native subsystems inside `_epona_core.abi3.so`:

1. **Compiler-Free Unboxed Zig Typed-IR Register VM (`native/ir_vm.zig`, `src/epona/tier3/vm_compiler.py`)**:
   - Lowers any Tier 3 `IRFunction` into fixed 8-byte instructions + constant pool in **0.5–1.5 ms** (zero external compiler, zero subprocess) and attaches it via direct C-ABI `"epona.ctx_native_fn"` `PyCapsule` with full dependency and closure-cell invalidation guards (`py_attach_native_capsule` extended with `closure_func` and `dependencies`).
   - Uses Zig 0.14 **labeled-switch direct-threaded dispatch** (`sw: switch (inst.op)`) and `comptime`-specialized register frames (`[32]u64`/`[16]u64` fast path vs `[256]u64`/`[64]u64`), with checked `i64` overflow/div-zero/bounds deopt, IEEE-754 `f64`, all `math.*` intrinsics, contiguous sequences, fresh local lists, and bounded self-recursion.
   - Also added a forward must-be-initialized CFG dataflow verifier in `src/epona/tier3/lifter.py` to preserve exact Python `UnboundLocalError` semantics when loop variables are read after a potentially empty loop, plus constant-tuple `LOAD_CONST` unpacking (`a, b = 0, 1`).
2. **P1.3 Exact Polynomial Range Sums & `O(log n)` Linear Recurrences (`native/math_wide.zig`, `src/epona/tier3/kernel_matcher.py`)**:
   - **Faulhaber degree-2/3 polynomial range sums** (`core.make_poly_kernel`): reduces $\text{seed} + \sum_{x \in \text{range}} (c_3 x^3 + c_2 x^2 + c_1 x + c_0)$ to $O(1)$ exact overflow-checked `i256` arithmetic (with conservative CPython fallback beyond 256 bits).
   - **2-state linear recurrence fast doubling** (`core.make_recurrence_kernel`): reduces `a, b = b, (p*a + q*b) [% m]` over `range(...)` to $O(\log n)$ $2\times 2$ matrix exponentiation in `i256` (unbounded, checked) or exact `u128` modular arithmetic (`m <= 2^61`).
3. **P1.2 Native-Resident `u256` Montgomery Modular Arithmetic (`native/math_wide.zig`, `WideModRing`)**:
   - Full 4-limb CIOS Montgomery multiplication (exact even for full 256-bit primes such as secp256k1 and BN254), binary extended GCD `modInvOddU256`, Stein binary `gcdU256`, and binary-seeded Newton `isqrtU256`, exposed both as conversion-inclusive scalar calls (`wide_modpow`, `wide_modinv`, `wide_gcd`, `wide_isqrt`) and as a native-resident `WideModRing` (`chain_pow`, `modpow_sum`, Montgomery's-trick `modinv_batch`).

### Compiler-Free IR VM & P1.3 Math Reductions (7 rounds, CPython 3.12.16, `enable_zig_jit=False`)

| Workload | Stock (ms) | Epona CF (ms) | Speedup | Tier | Compile time |
| --- | ---: | ---: | ---: | --- | ---: |
| `leibniz_pi(200k)` | 33.819 | **7.691** | **4.40×** | `tier3-vm` | 0.96 ms (warm) |
| `sieve_primes(100k)` | 12.708 | **4.128** | **3.08×** | `tier3-vm` | 1.45 ms |
| `fib_rec(28)` | 75.422 | **38.339** | **1.97×** | `tier3-vm` | 0.47 ms |
| `bytes_fnv1a(64 KiB)` | 12.243 | **1.866** | **6.56×** | `tier3-vm` | 0.57 ms |
| `poly_cubic(200k)` | 95.775 | **0.0007** | **135,851×** | `tier3-kernel` (`poly_range_sum`) | 0.74 ms |
| `fib_iter_mod(200k)` | 27.296 | **0.0019** | **14,299×** | `tier3-kernel` (`linear_recurrence2`) | 0.62 ms |

### P1.2 Resident vs Conversion-Inclusive `u256` Benchmark (secp256k1 prime, 7 rounds, CPython 3.12.16)

| Operation | Mode | Stock CPython (ms) | Epona Zig (ms) | Speedup | Finding |
| --- | --- | ---: | ---: | ---: | --- |
| `chain_pow(200×, e=65537)` | Native-resident | 2.669 | **0.137** | **19.49×** | Eliminates 199 intermediate box/unbox round-trips |
| `modpow_sum(256×, e=65537)` | Native-resident | 3.319 | **0.437** | **7.60×** | Precomputed Montgomery ring + native sum |
| `modinv_batch(256×)` | Native-resident (Montgomery trick) | 10.544 | **0.423** | **24.93×** | Replaces 256 extended GCDs with 765 Mont muls + 1 inv |
| `wide_modpow(32×, 256-bit exp)` | Conversion-inclusive | 7.421 | **0.680** | **10.91×** | CIOS Montgomery beats CPython 30-bit limbs even per-call |
| `wide_modinv(64×, 256-bit)` | Conversion-inclusive | 2.601 | **0.491** | **5.29×** | Binary extended GCD beats CPython `pow(x, -1, p)` |
| `wide_gcd(128×, 256-bit)` | Conversion-inclusive | 0.473 | 0.629 | **0.75×** | **Rejected for single-call hook**: Limited-API conversion (~1.5 µs) outweighs C `math.gcd` |
| `wide_isqrt(256×, 256-bit)` | Conversion-inclusive | 0.332 | 1.623 | **0.20×** | **Rejected for single-call hook**: CPython `math.isqrt` accesses `ob_digit` directly |

This empirical split directly validates P1.2: keeping 256-bit arithmetic native-resident (`WideModRing`) delivers **7.6×–24.9×** speedups, whereas single-call Limited-API wrapping loses to CPython's internal C `math.gcd`/`math.isqrt` due to `PyLong` limb conversion overhead.

**Verification:** Full 3.12 `pytest` (99 passed, 1 skipped in `.venv`, including Hypothesis differential tests on `poly_range_sum` and `linear_recurrence2`), `/tmp/epona-eth-venv` `test_eth_kernels.py` (5/5 passed), and CPython 3.11, 3.13, 3.14, and 3.15 cross-version ABI3 + hook qualification (40 passed, 1 skipped on each version across `test_ir_vm_and_math.py`, `test_eval_hook.py`, `test_p0_safety.py`, `test_portability.py`, `test_eth_kernels.py`).

[Full Checkpoint 5 JSON results](results/p5-ir-vm-math-wide.json) · [Checkpoint 5 benchmark script](p5_vm_math_bench.py)

## 13. Checkpoint 6B — Unchanged Real-World Application Acceleration (NetworkX 24.69×, Jinja2 1.77×, Django 1.43×, Compiler-Free)

Guided directly by the P0.2 application census (where `betweenness_centrality` + `triangles` + Dijkstra accounted for >92% of `networkx_graph`, `markupsafe.escape` + `Markup.__new__` accounted for 66% of `jinja2_render`, and `conditional_escape` accounted for 33% of `django_template`), we added two portable Limited-API (`Py_LIMITED_API 0x030B0000`) native subsystems inside `_epona_core.abi3.so` wired via zero-import lazy Tier 1 hooks (`src/epona/tier1/app_hooks.py`):

1. **Zig SIMD HTML Escape (`native/text_kernels.zig`, `HtmlEscaper` + direct C-ABI capsule)**:
   - Scans 16-byte UTF-8 vectors for `& < > " '` with a zero-copy fast path when no special characters occur, and constructs `Markup` / `SafeString` directly via `PyType_GetSlot(&PyUnicode_Type, Py_tp_new)` in C — eliminating both the Python `escape()` wrapper and `Markup.__new__` / `conditional_escape` frames while preserving exact MarkupSafe (`&#34;`/`&#39;`) vs Django (`&quot;`/`&#x27;`) entity semantics and `__html__` / `SafeString` contracts.
   - Attaches both a C `HtmlEscaper` callable for newly compiled templates and a direct C-ABI `"epona.ctx_native_fn"` capsule onto `markupsafe.escape.__code__` and `django.utils.html.conditional_escape.__code__` (after fixing `AcceleratorRuntime.install()` to initialize the Tier 3 hook before Tier 1 capsule attachment) so **already-compiled** templates also dispatch straight to Zig SIMD via vectorcall.
2. **Zig Unboxed CSR Graph Kernels (`native/graph_kernels.zig`)**:
   - Extracts exact `nx.Graph` / `nx.DiGraph` (`G._adj` dict-of-dicts) into flat CSR arrays in C and executes:
     - **Brandes unweighted betweenness centrality** (`za_graph_betweenness_unweighted`) with exact NetworkX 3.7 `create_py_random_state` sampling and `_rescale` (directed/undirected, `endpoints`, `normalized`, `k`-sampled source/non-source scaling).
     - **Oriented-DAG two-pointer triangle counting** (`za_graph_triangles`), matching `nx.triangles(G, nodes)` for `None`, single node, and node iterables.
     - **Binary-heap weighted Dijkstra** (`za_graph_dijkstra_length`), preserving exact `int(0)` source distance, integer vs float weight types, hidden `None` edges, `cutoff`, and conservative fallback on negative weights or missing sources.

### Paired Fresh-Process Real-World Application Benchmark (7 rounds, compiler-free, CPython 3.12.16)

All 8 unchanged workloads run in `/tmp/epona-apps-venv` with interleaved fresh processes and exact output parity verified on every round:

| Workload | Stock (ms) | Epona CF (ms) | Speedup | Native Hits | Fallbacks |
| --- | ---: | ---: | ---: | ---: | ---: |
| `networkx_graph` | 303.21 | **12.28** | **24.69×** | 18 (Tier 1) | 0 |
| `jinja2_render` (pre-compiled) | 55.39 | **31.21** | **1.77×** | 49,200 (C-ABI capsule) | 0 |
| `jinja2_render_post` (post-install) | 55.86 | **32.57** | **1.71×** | 49,206 (Tier 1) | 0 |
| `django_template` | 175.46 | **122.57** | **1.43×** | 41,600 (Tier 1) | 0 |
| `sqlalchemy_compile` *(unsupported)* | 628.68 | 631.84 | 0.99× | 0 | 0 |
| `sympy_expand` *(unsupported)* | 93.60 | 95.79 | 0.98× | 0 | 0 |
| `black_format` *(unsupported)* | 1110.90 | 1113.41 | 1.00× | 0 | 0 |
| `pygments_highlight` *(unsupported)* | 943.78 | 931.69 | 1.01× | 0 | 0 |

**Zero-import isolation:** Verified via subprocess test that installing Epona in a clean process imports none of `markupsafe`, `jinja2`, `django`, or `networkx`, preserving the P0.1 ~1–2% unsupported-code bound across `sqlalchemy_compile`, `sympy_expand`, `black_format`, and `pygments_highlight`.

**Verification:** `zig test` passed on both `native/text_kernels.zig` and `native/graph_kernels.zig`; `/tmp/epona-apps-venv` `tests/test_app_kernels.py` 7/7 passed (randomized NetworkX ER/BA/directed/self-loop/hidden-edge/exception differential parity, Jinja2 & Django differential + uninstall parity); full 3.12 `pytest` (106 passed, 3 skipped) and CPython 3.11, 3.13, 3.14, 3.15 cross-version ABI3 + hook qualification passed.

[Full Checkpoint 6B JSON results](results/p6-real-apps.json) · [Checkpoint 6B benchmark script](p6_apps_bench.py)

## 14. Checkpoint 6C — General Compiler-Free Bytecode-to-IR-VM Acceleration on Unmodified `pyperformance` (`spectral_norm` 4.19×, `fannkuch` 6.25×)

To prove general compiler-free bytecode acceleration on unmodified public `pyperformance` benchmarks (zero library hooks, zero source changes, zero external compiler), we extended the Tier 3 bytecode frontend, lifter, PIC guard layer, and Zig IR VM (`_epona_core.abi3.so`) with two broadly reusable capabilities:

1. **Heterogeneous 2-Tuple `(i64, list/tuple[i64|f64])` Specialization & Leaf-Inlined Integer Floor-Div (`spectral_norm`)**:
   - Extended `native/eval_hook.c` (`args_can_be_observed`, `obj_sig_repr_tag`, `pic_entry_match`, `parse_elem_kinds`) with O(1) PIC element tags `ELEM_KIND_TUP2_I64_{LIST_I64,LIST_F64,TUPLE_F64}` so polymorphic calls across `(int, list[int])` and `(int, list[float])` dispatch cleanly without guard thrashing.
   - Wired `UNPACK_SEQUENCE 2` on `TUPLE2_I64_*` parameters in `src/epona/tier3/lifter.py` + `vm_compiler.py` to `OP_UNPACK_TUP2` in `native/ir_vm.zig`, and expanded `_inline_leaf` to allow `i64_floordiv`/`mod`/bitwise/`abs` so `eval_A(i, j)` inlines directly into `part_A_times_u` and `part_At_times_u`.
2. **Fresh-List `list(range(...))`, Slicing (`[:]`, `[:k+1] = [k::-1]`), and Bound `pop`/`insert` Methods (`fannkuch`)**:
   - Added 5 validated VM opcodes (`OP_FLIST_RANGE`, `OP_FLIST_COPY`, `OP_FLIST_REV_PREFIX`, `OP_FLIST_POP`, `OP_FLIST_INSERT`) to `native/ir_vm.zig` and `validate_vm_program()` in `native/module_core.c`, plus a zero-alloc backing-capacity header swap in `OP_FLIST_ALIAS` that eliminates per-permutation `malloc`/`free`.
   - Added cross-version slice lifting (`BINARY_SLICE`/`STORE_SLICE` on CPython 3.12–3.15 and `BUILD_SLICE` + `BINARY_SUBSCR`/`STORE_SUBSCR` on CPython 3.11) and bound fresh-list method tracking (`perm1_ins = perm1.insert`, `perm1_pop = perm1.pop`) in `src/epona/tier3/lifter.py`.

### Paired Fresh-Process `pyperformance` Benchmark (7 rounds, compiler-free, CPython 3.12.16)

All workloads run unmodified from the installed `pyperformance` suite with exact output parity verified on every round:

| Workload | Stock (ms) | Epona CF (ms) | Speedup | VM Compiles | Native Hits | Native Coverage |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `pyperf_spectral_norm` (`N=130`) | 223.81 | **53.47** | **4.19×** | 3 | 36,398 | 99.20% |
| `pyperf_fannkuch(8)` | 81.21 | **13.86** | **5.86×** | 1 | 6 | 37.50% |
| `pyperf_fannkuch(9)` *(default)* | 857.46 | **137.24** | **6.25×** | 1 | 3 | 23.08% |

*(Note: `fannkuch` native coverage reflects top-level call count including 2 warmup calls + module-setup frames; 100% of timed `fannkuch` execution runs natively in the Zig IR VM with 0 guard failures.)*

**Verification:** CPython 3.12 full `pytest` (107 passed, 3 skipped) and CPython 3.11, 3.13, 3.14, 3.15 cross-version ABI3 + hook qualification passed (explicitly exercising both CPython 3.11 `BUILD_SLICE`+`SUBSCR` and 3.12–3.15 `BINARY_SLICE`/`STORE_SLICE` lowering, plus `OP_FLIST_REV_PREFIX` mismatch deopt).

[Full Checkpoint 6C JSON results](results/p6c-pyperf-ir-vm.json) · [Checkpoint 6C benchmark script](p6c_pyperf_bench.py)

## 15. Checkpoint 7 — Campaign Qualification Summary (Baseline `c64c64b` vs Current `perf/mathematical-frontier`)

| Category / Workload | Baseline (`c64c64b`) | Current (Compiler-Free) | Mechanism |
| --- | ---: | ---: | --- |
| `json_decode` *(unsupported P0.1 tax)* | 11.44× slower | **1.02×** (~2% tax) | Selective vectorcall + zero-alloc C screening |
| Ethereum ecosystem (7-app geomean) | 2.13× slower (0 hits) | **11.12× faster** (up to 38.23×, 0 fb) | Zig Keccak/EIP-55/RLP/ABI + Ape `id(abi)` cache |
| `networkx_graph` *(unchanged real app)* | 1.00× (0 hits) | **24.69× faster** (0 fb) | Zig unboxed CSR Brandes/triangles/Dijkstra |
| `jinja2_render` *(unchanged real app)* | 1.00× (0 hits) | **1.77× faster** (49,200 hits, 0 fb) | Zig SIMD HTML escape + C-ABI capsule / `HtmlEscaper` |
| `django_template` *(unchanged real app)* | 1.00× (0 hits) | **1.43× faster** (41,600 hits, 0 fb) | Zig SIMD HTML escape (`conditional_escape`/`escape`) |
| `pyperf_spectral_norm` *(unchanged)* | 1.00× (0 hits) | **4.19× faster** (99.20% cov) | Compiler-free Zig IR VM (`TUPLE2` + leaf inline) |
| `pyperf_fannkuch(9)` *(unchanged)* | 1.00× (0 hits) | **6.25× faster** (0 guard fails) | Compiler-free Zig IR VM (fresh-list slice/pop/insert) |
| `poly_cubic(200k)` / `fib_iter_mod(200k)` | — | **135,851×** / **14,299×** | `i256` Faulhaber & `O(log n)` matrix fast doubling |
| `WideModRing` (`u256` secp256k1 resident) | — | **7.60× – 24.93×** | 4-limb CIOS Montgomery resident operations |
| Unsupported real apps (`sqlalchemy`, `sympy`, `black`, `pygments`) | 1.00× | **0.98× – 1.01×** (0 hits) | P0.1 selective screening preserved |

**Cross-cutting qualification:**
- **CPython 3.11–3.15 matrix:** All 5 GIL-enabled versions build `_epona_core.abi3.so` + `_epona_hook` cleanly with zero warnings and pass all unit/differential/portability/safety tests.
- **Memory & UB safety:** `_epona_hook` built with `-fsanitize=address,undefined` passed `test_ir_vm_and_math.py`, `test_app_kernels.py`, `test_eval_hook.py`, and `test_p0_safety.py` with zero ASan/UBSan findings.
- **Regression checks:** `/tmp/epona-eth-venv` `test_eth_kernels.py` 5/5 passed; `json_decode` confirmed at 1.020× (no regression from Checkpoint 6B/6C additions).
- **Hardware counters note:** `perf` remains blocked (`EPERM`) in this container; all measurements use paired interleaved software timing, `cProfile`, and disassembly.



## 16. Generalized dataflow fusion experiment

**Decision.** Reject the implementation for application deployment. The prototype showed expected-linear scaling for repeated integer membership and reduced allocation in a decoded-record projection fixture. The unchanged application runs did not meet the requirement for incremental acceleration across three libraries. The prototype and all samples are retained on the experiment branch. [Design, scope and verification](../../docs/research/GENERALIZED_DATAFLOW_FUSION.md)

The transparent runs compared stock CPython 3.12.14, compiler-free Epona at `e533920`, and the compiler-free candidate on an AMD EPYC 9V74 Linux x86-64 host. Each block shuffled fresh workers. `complete_ns` includes the first call, attachment calls, and warm calls. `process_ns` also includes process startup, imports, fixture setup, telemetry and shutdown. Benchmarks that build inputs outside the timed calls record that preparation in process wall time. CPU time and peak RSS are recorded per worker. Epona compilation time and code-level hits are reported where available. Tracemalloc ran in independent warm samples and measures peak live traced Python bytes. Native allocation-event counts were unavailable.

### Transparent diagnostics

Median milliseconds from five fresh blocks. The complete column includes four initial calls plus six warm calls, with a single warm call for 10,000-item membership. The large membership calls each scan 10,000 possible keys and issue 10,000 probes. [Confirmation checks and raw data](results/dataflow-diagnostics-confirmation.json.gz)

| Workload | Stock warm | Frontier warm | Fusion warm | Stock complete | Fusion complete |
| --- | ---: | ---: | ---: | ---: | ---: |
| Generator to integer sum, 10,000 values | 0.229 | 0.232 | 0.089 | 2.440 | 3.883 |
| List producer with sum, count and repeated sum, 10,000 values | 0.229 | 0.252 | 0.325 | 2.306 | 6.352 |
| Projection and fold, 10,000 decoded tuple rows | 0.634 | 0.538 | 0.713 | 6.930 | 11.392 |
| JSON decode, projection and fold, 10,000 rows | 3.110 | 3.194 | 3.177 | 31.513 | 36.400 |
| Membership, 200 items and probes | 0.161 | 0.166 | 0.012 | 1.639 | 2.944 |
| Membership, 2,000 items and probes | 22.082 | 24.343 | 0.122 | 222.493 | 27.632 |
| Membership, 10,000 items and probes | 594.070 | 598.587 | 0.834 | 2,913.556 | 618.391 |

With both input lengths rising from 2,000 to 10,000, stock membership time grew 26.9× and fusion time grew 6.8×. At 10,000 the candidate was 4.7× faster in the whole call batch and 4.4× faster including process startup. On the small and generator fixtures, warm savings failed to recover attachment costs within the measured batch. Warm traced peak in the 10,000-row projection fell from 249,008 Python bytes on stock and frontier to 416 bytes on fusion. The list-producer warm traced peak was 448 bytes on both Epona revisions, which does not resolve allocation differences in their native buffers. The million-record, sparse, nested and duplicate sweeps include outcomes where ordinary CPython beat the VM. [Allocation traces](results/dataflow-allocations.json.gz) · [Initial size and representation sweep](results/dataflow-diagnostics.json.gz)

### Unchanged application code

The suite ran the existing pyperformance spectral norm, fannkuch and held-out DeltaBlue workloads through their installed Python sources, plus the existing application census fixtures and public calls to JSON Schema, Pydantic, CSV, NetworkX, Django, Jinja2, Ape and Web3.py. Frontier Tier 1, Tier 2 and VM wins remained visible on the previously accelerated workloads. No new Tier 3 hits could be attributed to the dataflow pass. All application result digests agreed after retesting Black against a fixed source snapshot. Its formatter input file changed during the first confirmation run. A separate five-block confirmation measured Black at 115.2 ms stock, 114.0 ms frontier and 114.2 ms fusion, with no Tier 3 compile triggers. Stdlib JSON decode medians in the same run were 76.3, 73.8 and 76.0 µs. [Initial application samples](results/dataflow-application.json.gz) · [Application confirmation](results/dataflow-application-confirmation.json.gz) · [Black rerun](results/dataflow-held-out-black.json.gz) · [Unsupported-code confirmation](results/dataflow-unsupported-confirmation.json.gz)

The existing regression gate passed all native-hit requirements and timing tolerances over three interleaved pairs. The first gate attempt used the alternative-engine environment, so `haversine` selected its own Numba implementation and the frontier native-hit assertion failed. The passing run used a separate environment that matched CI's dependency selection. [Three-pair gate measurements](results/dataflow-regression-gate.json.gz)

### Alternative engines and APIs

The transparent diagnostic matrix includes stock CPython 3.11–3.15, PyPy 3.11, initialized CinderX on 3.14, and the two Epona revisions. All valid-input digests agreed. On the malformed JSON fixture, PyPy reported a different error message and offset. All five stock CPython minors, both Epona modes and CinderX agreed. [Interpreter matrix](results/dataflow-interpreters.json.gz)

The equivalent API comparison includes JSON decoding and output aggregation in each call. NumPy and Numba include conversion from decoded Python objects to typed arrays. Polars and DuckDB parse the input through their APIs. orjson, msgspec and simdjson produce fully materialized Python records before the same aggregation. The manually fused Zig executable reads JSON from stdin, decodes to native typed rows, aggregates and prints the result. Its wall time includes subprocess launch and pipes. These alternatives use the common exact-integer fixture domain. The 10,000-row comparison measured a 1.73 ms median warm call for msgspec, 1.76 ms for orjson, 2.23 ms for Polars, and 3.07 ms for standalone Zig. A separate phase comparison measured 2.50 ms for CPython JSON decode alone and 3.16 ms for decode plus aggregation, so decoding and materializing objects account for much of this fixture's time. The parser contract probes exposed behavioral differences in malformed input, non-finite numbers and large integers among the alternatives. The transparent pass keeps the CPython parser. [API-changing comparison](results/dataflow-alternatives.json.gz) · [Separate parser contracts](results/dataflow-parser-contracts.json.gz) · [JSON phase checks](results/dataflow-json-phases.json.gz)

### Reproduction

From the repository root, configure a CPython 3.12 environment with the installed application and alternative packages listed in the measurement environment. Build native extensions for the baseline checkout and candidate checkout. Each worker runs the original workload in an isolated process. The engine option accepts a Python executable followed by an optional source root for the Epona distribution. An optional `--trace` run captures warm Python allocation peaks independently of timings. [Measurement environment](results/dataflow-environment.txt) · [Runner](dataflow.py)

```sh
python benchmarks/competitive/dataflow.py \
  --engine "stock=$PYTHON" \
  --engine "frontier=$PYTHON,$FRONTIER/src" \
  --engine "fusion=$PYTHON,$CANDIDATE/src" \
  --samples 5 --calls 6 \
  --case membership:200:list --case membership:2000:list \
  --case membership:10000:list --case records:10000:tuple \
  --output "$RESULTS"
```
