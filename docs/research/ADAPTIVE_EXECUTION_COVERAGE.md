# Campaign B — Adaptive Execution Coverage & Runtime Overhead Frontier

**Branch:** `research/adaptive-execution-coverage`  
**Research baseline:** `2e8b00c` (`origin/research/merged-runtime-score`)  
**Runtime checkpoint:** `10aba48`  
**Hardware / Isolation:** Linux x86_64 (Intel Xeon @ 2.30 GHz, AVX2/FMA/BMI2), all benchmark subprocesses pinned to CPU 1 (`os.sched_setaffinity(0, {1})`), uncontended serial execution in 5 randomized blocks (3 blocks for full Ape plugin discovery).  
**Runtimes qualified:** Stock CPython 3.14.10 & 3.12.16, Baseline Epona (`2e8b00c`), Candidate Epona (`10aba48`), CinderX `2026.11.23.0` (CPython 3.14), PyPy `3.11.17` (PyPy `8.0.1`), and Ethereum/Ape environment (`eth-ape 0.8.56`, `eth-abi 6.0.0`, `evm-trace 0.3.1`, `rlp 5.0.0`, `web3 8.0.0` on CPython 3.12.16).

---

## 1. Exclusive-CPU Attribution of the Six Zero-Hit General Python Workloads

Baseline `2e8b00c` ([`MERGED_RUNTIME_SCORE.md`](MERGED_RUNTIME_SCORE.md)) showed that on the eight-workload pyperformance panel, only `spectral_norm` (Tier 3) and `django_template` (Tier 1) recorded native hits, while six workloads (`richards`, `deltablue`, `nbody`, `json_loads`, `float`, `nqueens`) recorded zero native hits.

We ran two strictly separated passes per workload ([`coverage_profile.py`](../../benchmarks/competitive/frontier/coverage_profile.py)): (1) uninstrumented stock `cProfile(time.process_time)` to rank functions by **exclusive (self) CPU time**, and (2) Epona admission diagnostics (`admission_diagnostics=True` on CPython 3.14) plus partial-region probing (`enable_partial_execution=True` on CPython 3.12). Raw attribution logs are archived in [`zero_hit_attribution.txt`](../../benchmarks/competitive/results/adaptive-coverage/zero_hit_attribution.txt).

| Workload | Top Exclusive-CPU Functions (% of Total Stock CPU) | Baseline Epona Admission Stage | Hooked 0-Hit Funcs | Max Scalar Prefix (ops) | Structural Blocker |
| --- | --- | --- | ---: | ---: | --- |
| `richards` | `runTask` (19.3%), `schedule` (15.2%), `isTaskHoldingOrWaiting` (8.8%), `DeviceTask.fn` (7.2%), `HandlerTask.fn` (7.1%), `qpkt` (6.1%) | `structural_rejection` (`screen_code`) | 0 | 3 / 48 | Polymorphic OOP attribute loads (`LOAD_ATTR`) and `RAISE_VARARGS` |
| `deltablue` | `ScaleConstraint.execute` (23.1%), `output` (9.9%), `Plan.execute` (9.5%), `input` (8.4%), `add_propagate` (4.9%) | `structural_rejection` (`screen_code`) | 0 | 2 / 15 | Tiny OOP constraint methods (`LOAD_ATTR` / method dispatch) |
| `nbody` | `advance` (65.5%) | `unsupported_call_shape` (`ADMISSION_CALL_SHAPE`) | **4** (`advance`, `report_energy`, `offset_momentum`, `combinations`) | 1 / 186 | Called with 2 args for 4-param default signature (`nargs != co_argcount`) + nested list mutation (`STORE_SUBSCR`) |
| `json_loads` | stdlib `json.decoder.raw_decode` (28.2%), `decode` (20.3%), `loads` (11.7%), `re.Pattern.match`/`end` (11.5%), `bench_json_loads` (5.4%) | `structural_rejection` / stdlib C | 0 | 2 / 132 | Tiny JSON strings (<750 B, below 2,048 B `simdjson` threshold); already C-accelerated `_json` |
| `float` | `Point.__init__` (23.0%), `benchmark` (17.7%), `Point.normalize` (15.6%), `maximize` (7.9% + 7.6%), `math.cos`/`sin`/`sqrt` (22.0%) | `structural_rejection` (`screen_code`) | 0 | 8 / 21 (2 / 44 in `normalize`) | Mutable user-class instances (`STORE_ATTR`/`LOAD_ATTR` on `Point.x/y/z`) |
| `nqueens` | `n_queens` (28.0%), `permutations` (26.1%), `<genexpr>` (40.6%) | `structural_rejection` (`function_flags`) | 0 | 0 / 194 | 100% Python generators (`CO_GENERATOR`) |

### Key Attribution Takeaways
1. **Call-count profiling would mislead; exclusive-CPU attribution isolates the exact blockers:** 65.5%–94.7% of CPU time in all six workloads sits inside OOP dynamic attribute dispatch (`richards`, `deltablue`, `float`), Python generators (`nqueens`), tiny C-accelerated `_json` payloads (`json_loads`), or default-argument nested-list physics (`nbody.advance`).
2. **Only `nbody` suffered persistent zero-hit hooking** (`4` hooked functions): `advance(dt, n, bodies=SYSTEM, pairs=PAIRS)` was invoked with 2 positional arguments, hitting `ADMISSION_CALL_SHAPE` on every call without unhooking.

---

## 2. Unsuccessful Admission & Interception Overhead Reduction

In [`native/eval_hook.c`](../../native/eval_hook.c), we introduced three conservative, zero-semantic-risk interception reductions:
1. **O(1) pre-filter in `func_watch_callback` (`PyFunction_EVENT_CREATE`):** Immediately returns before `is_excluded_module`, `co_extra`, or bytecode scanning when `co_flags` marks a generator/coroutine/`*args`/`**kwargs`, `co_argcount > 8`, `co_kwonlyargcount != 0`, or `co_name[0] == '<'` (when `!g_admission_diagnostics`).
2. **Bounded `ADMISSION_CALL_SHAPE` backoff in `za_func_vectorcall`:** Allocates cold `CodeMeta` on the first shape miss (`kwnames != NULL || nargs != co_argcount`) and unhooks only after **16 consecutive misses** while `pic_count == 0`—eliminating persistent interception on default-argument functions like `nbody.advance` without ever prematurely unhooking functions that receive a single warm-up keyword call before hot positional calls.
3. **Bounded rejected-signature backoff in `za_eval_cold_vc`:** Tracks consecutive rejected-signature hits in zero-padding `SpecState.rej_sig_hits` (never polluting `CodeMeta.retries`) and unhooks/blacklists after **64 consecutive hits** when `pic_count == 0`, preserving polymorphic PIC promotion ([`test_eval_hook.py`](../../tests/test_eval_hook.py)).

### Cross-Runtime Qualification — 8 General PyPerformance Workloads (CPython 3.14 / PyPy 3.11)

5 randomized blocks, pinned to CPU 1. Raw archive: [`pyperf_qualify.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/pyperf_qualify.jsonl.gz).

| Workload | Stock 3.14 proc (work) | Base Epona `2e8b00c` proc (work) | Cand Epona `10aba48` proc (work) | CinderX 3.14 proc (work) | PyPy 3.11 proc (work) | Cand Hits (T1 / T3) | Cand vs Stock (proc / work) | RSS MB (Stock / Cand / CX / PyPy) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| `spectral_norm` | 585.8 (438.9) | 305.9 (145.2) | **312.9 (151.0)** | 916.0 (714.5) | 392.7 (56.5) | 0 / **15,598** | **1.87× / 2.91×** | 26.8 / 33.9 / 59.4 / 97.6 |
| `django_template` | 638.7 (250.3) | 578.1 (168.9) | **576.9 (167.8)** | 1,593.4 (617.5) | 874.1 (166.3) | **100,000** / 0 | **1.11× / 1.49×** | 49.4 / 54.4 / 92.5 / 120.4 |
| `richards` | 279.5 (125.1) | 293.7 (124.8) | 291.4 (124.3) | 599.9 (241.9) | 468.4 (134.0) | 0 / 0 | 0.96× / **1.01×** | 27.0 / 31.3 / 46.2 / 99.2 |
| `deltablue` | 203.4 (46.1) | 215.8 (45.1) | 220.4 (47.7) | 547.4 (147.3) | 556.2 (225.6) | 0 / 0 | 0.92× / 0.97× | 27.9 / 32.1 / 43.6 / 100.6 |
| `nbody` | 557.6 (409.8) | 565.3 (403.1) | 565.9 (407.5) | 995.1 (783.1) | 400.3 (75.4) | 0 / 0 | 0.99× / **1.01×** | 26.9 / 31.0 / 60.7 / 97.5 |
| `json_loads` | 168.1 (23.3) | 181.9 (23.3) | 183.5 (23.1) | 467.5 (58.6) | 336.9 (15.3) | 0 / 0 | 0.92× / **1.01×** | 26.8 / 31.1 / 41.8 / 96.7 |
| `float` | 261.3 (117.6) | 274.2 (118.8) | 275.3 (118.5) | 580.5 (252.0) | 341.7 (23.5) | 0 / 0 | 0.95× / 0.99× | 43.7 / 47.8 / 62.3 / 98.6 |
| `nqueens` | 502.4 (356.9) | 524.8 (366.3) | 526.6 (369.6) | 959.7 (760.0) | 516.0 (195.6) | 0 / 0 | 0.95× / 0.97× | 26.8 / 31.1 / 60.6 / 98.5 |

**Observation:** Across all six zero-hit workloads, steady-state workload time is within ±1–3% of stock CPython (`0.97×–1.01×`); the remaining 8–17 ms complete-process gap is dominated by one-time `import epona` + `epona.install()` startup (~13 ms) rather than per-call interception. By contrast, CinderX adds 300–950 ms process overhead (`0.36×–0.64×`) and PyPy adds ~150–350 ms startup + ~3× RSS.

---

## 3. Ape Profiling, Recursive Nested EVM ABI, and Codec Preservation

Profiling Ape's three cold/unsupported bottlenecks ([`ape_bottleneck_profile.py`](../../benchmarks/competitive/frontier/ape_bottleneck_profile.py), archived in [`ape_bottlenecks.txt`](../../benchmarks/competitive/results/adaptive-coverage/ape_bottlenecks.txt)) revealed:
1. **Ape plugin initialization (`ape.networks.ecosystem_names`):** Dominated by pure import/discovery machinery (`builtins.compile` 12.6%, `py_ecc` field init 9.8%, `isinstance` 5.6%, `inspect.getmodule`/`ismodule` 5.9%, `hasattr` 2.7%). Uncontended paired timing shows Epona adds only **+3.77%** (+94.6 ms on a 2,506 ms cold discovery).
2. **Ape trace conversion (`evm_trace.get_calltree_from_geth_trace`, 4,000 frames):** **58.4% of exclusive CPU** is spent in Python `Enum` equality and descriptor lookups (`evm_trace/enums.py:__eq__` 25.1%, `enum.__get__` 16.8%, `getattr` 8.3%, `enum.value` 8.2%), plus 15.3% in `_create_node`. Candidate Epona cut Epona's workload overhead from +11.1 ms (`2e8b00c`) to **+2.1 ms** (-81% overhead).
3. **Nested EVM ABI (`["(uint256,uint256[])[]"]`, 64 encode+decode round-trips):** Baseline `2e8b00c` only parsed flat ABI types (`uint256`, `address`, `bytes`, `T[]`, `T[k]`), falling back 100% of the time on nested tuples/arrays (`0` hits, `0.99×`).

In [`native/eth_kernels.zig`](../../native/eth_kernels.zig), we preserved the flat ABI fast path untouched and added a stack-allocated recursive `AbiArena` (`MAX_ABI_NODES=64`, `MAX_ABI_DEPTH=8`, `tryAbiEncodeNested` / `tryAbiDecodeNested`) handling arbitrary nested tuples `(T1, T2, ...)`, nested dynamic arrays `T[]`, and static arrays `T[k]` with strict/non-strict parity and conservative `GUARD_FALLBACK` on unsupported types (`fixed*`, `function`) or malformed/truncated buffers.

### Cross-Runtime Qualification — Ape & Preserved Ethereum Codecs (CPython 3.12.16)

Uncontended on CPU 1, 5 randomized blocks (3 for full plugin discovery). Raw archives: [`ape_qualify.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/ape_qualify.jsonl.gz) and [`ape_full_and_partial.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/ape_full_and_partial.jsonl.gz).

| Workload | Stock 3.12 proc (warm) | Base Epona `2e8b00c` proc (warm) | Cand Epona `10aba48` proc (warm) | Cand Hits (T1 / T3) | Cand vs Stock (proc / warm) | RSS MB (Stock / Cand) |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| **`eth_abi_nested`** (`(uint256,uint256[])[]`, 64×) | 1,378.1 (932.01 ms) | 1,414.3 (938.88 ms) | **460.0 (5.19 ms)** | **128** / 0 | **3.00× / 179.6×** | 34.8 / 36.4 |
| `eth_abi_flat` (preserved control, 256×) | 525.9 (96.08 ms) | 460.6 (1.54 ms) | **451.0 (1.44 ms)** | **512** / 0 | **1.17× / 66.7×** | 34.6 / 36.5 |
| `eth_rlp` (preserved control, 256×) | 408.0 (16.90 ms) | 403.6 (0.61 ms) | **401.4 (0.63 ms)** | **512** / 0 | **1.02× / 26.8×** | 33.6 / 35.4 |
| `eth_checksum_keccak` (preserved control, 512×) | 435.2 (47.00 ms) | 401.0 (1.37 ms) | **403.3 (1.38 ms)** | **1,024** / 0 | **1.08× / 34.1×** | 33.5 / 35.2 |
| `ape_trace_convert` (4,000 frames) | 595.3 (458.24 ms) | 615.4 (469.29 ms) | 610.0 (460.31 ms) | 0 / 0 | 0.98× / 1.00× | 44.2 / 46.0 |
| `ape_full_plugin_discovery` (`ecosystem_names`) | 2,506.2 (2,154.0 ms) | 2,606.1 (2,228.9 ms) | 2,600.8 (2,227.6 ms) | 0 / 2 | 0.96× / 0.97× | 77.1 / 78.9 |

All SHA-256 output digests matched identically across `stock_312`, `epona_base_312`, and `epona_cand_312`. Every existing optimized codec path (`eth_abi_flat`, `eth_rlp`, `eth_checksum_keccak`) preserved 100% of its native hits and warm speedups (`26.8×–66.7×`) with zero regression.

---

## 4. Tree Reductions, Prefix Scans, Relational Group-By, and Fused Materialization

We implemented Limited-API Zig kernels in [`native/scan_relational.zig`](../../native/scan_relational.zig) exposed via direct C-ABI `epona.ctx_native_fn` capsules in [`native/module_core.c`](../../native/module_core.c), recognized through exact normalized bytecode-witness verification in [`src/epona/tier3/scan_relational.py`](../../src/epona/tier3/scan_relational.py) and gated by selective O(1) screening (`epona_scan_relational_candidate` / `epona_groupby_candidate`) in [`native/py_frame_adapter.h`](../../native/py_frame_adapter.h).

5 randomized blocks on CPU 1 (CPython 3.14 / PyPy 3.11). Raw archive: [`scanrel_qualify.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/scanrel_qualify.jsonl.gz). All SHA-256 digests matched identically across all five runtimes.

| Workload | Stock 3.14 proc (work) | Base Epona `2e8b00c` proc (work) | Cand Epona `10aba48` proc (work) | CinderX 3.14 proc (work) | PyPy 3.11 proc (work) | Cand Hits | Cand vs Stock (proc / work) | RSS MB (Stock / Cand / PyPy) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- |
| **`range_sums`** ($n=20\text{k}, m=6\text{k}$, $O(n+m)$ prefix) | 3,741.4 (3,624.5) | 3,769.4 (3,639.2) | **131.8 (6.99)** | 3,727.4 (3,587.6) | 1,103.5 (888.3) | **3 / 3** | **28.39× / 518.5×** | 25.1 / 32.3 / 94.5 |
| **`range_mins`** ($n=20\text{k}, m=3\text{k}$, $O(n+m\log n)$ segtree) | 2,939.3 (2,828.9) | 2,951.6 (2,825.2) | **130.6 (6.59)** | 2,995.3 (2,843.2) | 552.8 (331.8) | **3 / 3** | **22.51× / 429.3×** | 24.3 / 31.4 / 95.0 |
| **`groupby_sum`** ($n=50\text{k} \to 256$ keys, insertion-ordered) | 179.3 (38.29) | 191.3 (39.07) | **178.5 (24.86)** | 210.0 (44.50) | 252.8 (17.41) | **8 / 8** | **1.00× / 1.54×** | 28.1 / 37.5 / 91.6 |
| **`fused_zip_affine`** ($n=50\text{k}$, $2x+3y+1$) | 203.3 (67.33) | 214.9 (71.28) | **183.3 (38.27)** | 225.8 (68.22) | 243.2 (24.82) | **10 / 10** | **1.11× / 1.76×** | 31.0 / 37.5 / 106.4 |
| `prefix_sum` ($n=50\text{k}$, single-pass boxing) | 148.9 (31.84) | 184.7 (53.96) | 155.7 (27.82) | 186.1 (40.79) | 243.8 (26.92) | 10 / 10 | 0.96× / 1.14× | 28.9 / 36.2 / 110.4 |
| `fused_filter_map` ($n=50\text{k}$, single-pass boxing) | 146.6 (29.33) | 181.5 (52.19) | 156.0 (26.58) | 173.1 (30.40) | 230.5 (17.74) | 10 / 10 | 0.94× / 1.10× | 26.5 / 33.7 / 95.2 |
| `prefix_max` *(negative finding: pointer reuse)* | 134.7 (18.88) | 183.9 (54.12) | 157.0 (27.50) | 173.4 (26.78) | 244.9 (29.48) | 10 / 10 | **0.86× / 0.69×** | 26.0 / 36.1 / 115.5 |
| `neg_tiny_scan` *(control: $n=16$, 5,000 calls)* | 103.3 (4.62) | 129.5 (19.54) | 129.8 (21.68) | 127.7 (9.21) | 207.4 (8.01) | 4,999 *(base IR-VM)* | 0.80× / 0.21× | 23.3 / 31.1 / 89.8 |
| `neg_float_scan` *(control: floats)* | 100.9 (4.28) | 114.9 (8.30) | 115.6 (7.22) | 123.6 (5.58) | 201.4 (2.25) | 0 | 0.87× / 0.59× | 23.5 / 30.1 / 89.7 |
| `neg_bigint_prod` *(control: >i64 overflow)* | 96.0 (0.53) | 122.3 (14.22) | 123.3 (16.33) | 112.2 (0.55) | 200.1 (3.29) | 0 | 0.78× / 0.03× | 23.3 / 31.0 / 89.7 |

### Empirical Boundary Analysis (What Paid Off vs. What Did Not)
- **Clear adoption winners:**
  - **Complexity-reducing tree/prefix query kernels (`range_sums`, `range_mins`/`range_maxs`)** beat stock CPython by **22.5×–28.4× complete-process** (**429×–518× workload**), beat CinderX by **22.9×–28.3×**, and beat PyPy by **4.2×–8.4× complete-process** (**50×–127× workload**).
  - **Cardinality-reducing relational group-by (`groupby_sum`)** and **multi-stream fused materialization (`fused_zip_affine`)** deliver **1.54×–1.76×** workload gains and beat stock, baseline Epona, CinderX, and PyPy complete-process.
- **Honest negative / boundary findings (do NOT adopt blindly without boxing reuse):**
  - **`prefix_max` lost to stock CPython (`0.69×` workload):** Stock Python's `out.append(acc)` reuses existing `PyLongObject*` pointers via `Py_INCREF` with zero heap allocation, whereas `za_prefix_scan_i64` unboxes and allocates 50,000 new `PyLongObject`s via Limited-API `PyLong_FromLongLong`.
  - **Single-pass `O(n)` `list[int] -> list[int]` boxing (`prefix_sum`, `fused_filter_map`):** Although both improved strongly over baseline Epona's IR-VM (`53.96 -> 27.82 ms` and `52.19 -> 26.58 ms`), `PyLong_FromLongLong` allocation caps steady-state speedup at `1.10×–1.14×` vs stock CPython 3.14, failing to repay ~13 ms process startup on 30 ms jobs.
  - **`neg_tiny_scan` (`n=16`):** While `scan_relational` correctly refused `n=16`, baseline Epona's pre-existing Tier 3 IR-VM fallback still attached on `n=16` (`4.62 -> 21.68 ms`), showing that list-allocating IR-VM loops also need an element-count profitability floor before promotion to `main`.

---

## 5. Quantitative Evaluation of Partial-Region Execution

We evaluated Epona's CPython 3.12 compiler-free partial-region prefix executor (`native/partial_312.h`, `enable_partial_execution=True`) across all six zero-hit pyperformance workloads ([`partial_qualify.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/partial_qualify.jsonl.gz)) and a synthetic straight-line float-prefix crossover sweep (`96..1024` float ops preceding an opaque Python callback tail, [`partial_crossover.jsonl.gz`](../../benchmarks/competitive/results/adaptive-coverage/partial_crossover.jsonl.gz)).

| Workload / Control (CPython 3.12.16) | Stock 3.12 work | Epona `partial=False` work | Epona `partial=True` work | Partial Transitions | Exclusive CPU Recovered |
| --- | ---: | ---: | ---: | ---: | ---: |
| `richards` | 181.75 ms | 183.67 ms | 176.73 ms | **0** | **0.0%** |
| `deltablue` | 63.64 ms | 63.97 ms | 64.17 ms | **0** | **0.0%** |
| `nbody` | 487.32 ms | 481.07 ms | 489.92 ms | **0** | **0.0%** |
| `json_loads` | 27.86 ms | 28.31 ms | 28.04 ms | **0** | **0.0%** |
| `float` | 173.47 ms | 172.52 ms | 171.23 ms | **0** | **0.0%** |
| `nqueens` | 556.94 ms | 567.20 ms | 561.43 ms | **0** | **0.0%** |
| Synthetic float prefix (`96` ops + callback, 6k calls) | 10.07 ms | — | 29.29 ms (`0.34×`) | 4,977 | Net slower (handoff overhead) |
| Synthetic float prefix (`256` ops + callback, 6k calls) | 23.19 ms | — | 42.48 ms (`0.55×`) | 4,977 | Net slower (handoff overhead) |
| Synthetic float prefix (`512` ops + callback, 6k calls) | 40.28 ms | — | 66.36 ms (`0.61×`) | 4,977 | Net slower (handoff overhead) |
| Synthetic float prefix (`1024` ops + callback, 6k calls) | 78.74 ms | — | 78.23 ms (`1.01×`) | 0 *(exceeds code-size cap)* | 0.0% |

**Verdict:** Partial-region straight-line prefix execution recovers **0.0% of exclusive CPU** on all six zero-hit general Python workloads and Ape (every hot function hits `LOAD_ATTR`, `STORE_ATTR`, `LOAD_GLOBAL`, or `RETURN_GENERATOR` within ops 0–8). Even on synthetic 96–512 op straight-line float prefixes, the VM + frame-resume handoff overhead (~3.2–4.3 µs/call) is slower than CPython 3.12's specialized float bytecodes (`0.34×–0.61×`). Keep `enable_partial_execution=False` by default.

---

## 6. Verification & Regression Controls

- `zig test native/core_simd.zig`: 2/2 passed.
- CPython 3.12 pytest (`test_adaptive_coverage.py`, `test_eth_kernels.py`, `test_eval_hook.py`, `test_p0_safety.py`, `test_partial_execution.py`, `test_admission.py`, `test_aggregation.py`): **114 passed, 3 skipped, 0 failed**.
- CPython 3.14 pytest (`test_adaptive_coverage.py`, `test_eth_kernels.py`, `test_eval_hook.py`, `test_admission.py`): **29 passed, 1 skipped, 0 failed**.
- All preserved flat Ethereum codec tests (`eth_abi_flat`, `eth_rlp`, `eth_checksum_keccak`), polymorphic PIC promotion tests, builtin shadowing invalidation tests, and empty-slice/overflow exception-ordering checks passed with zero regressions.
