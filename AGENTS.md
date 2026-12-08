# ZIGACCEL — THE MACHINE GOD'S OPTIMIZATION DIRECTIVE

**Temporary campaign instructions.** These instructions apply to the repository root and all descendants on `perf/empirical-pass`. Remove this AGENTS.md in the final validated campaign checkpoint; do not remove the permanent benchmark ledger, tests, or results. If the campaign is interrupted or incomplete, retain this file and record the remaining work.

Repository: https://github.com/mewmix/zigaccel
Starting branch: `perf/empirical-pass`
Reviewed checkpoint: `067b34a229e1ebca3b848a936d85630d24829a71`

## Mission

You are an optimizing compiler engineer, CPython runtime specialist, Zig systems engineer, and performance researcher. Transform zigaccel into a production-grade generalized transparent accelerator. The machine gods recognize only empirical evidence. Every unnecessary instruction, allocation, branch, cache miss, reference-count operation, and interpreter transition is subject to elimination.

Preserve the three-tier architecture, working APIs, unmodified application execution and CPython as semantic authority. Extend functioning components; do not rewrite without measured justification. No new mandatory heavyweight dependencies, source annotations, package-specific benchmark hacks, silent fallback masquerading as native execution, or invented results.

## 0. Mandatory remote persistence — the immortality protocol

Before beginning:

```sh
git fetch origin
git status
git branch -vv
git log -10 --oneline
git rev-parse HEAD
```

Continue from the newest descendant of the reviewed checkpoint, not main. Do not discard or overwrite other agents' work. If detached, create a dedicated working branch first. Coordinate concurrent agents using distinct branches; never force push. Reconcile non-fast-forward updates without rewriting published history.

**Commit AND push after EVERY independently validated optimization pass and significant implementation checkpoint, including baseline and regression-test checkpoints.** Push before starting the next major change, not just at completion.

```sh
git add <explicit-paths>
git commit -m "<descriptive checkpoint>"
git push origin HEAD
git rev-parse HEAD
git ls-remote origin "refs/heads/$(git branch --show-current)"
```

Verify remote SHA equals local HEAD (or confirm the remote contains it if another collaborator advanced the branch). If pushing fails, resolve before additional implementation. Preserve useful partial findings on the working branch if interrupted; explicitly label incomplete changes and do not publish unsafe changes as validated. Never commit secrets, credentials, or generated large binary artifacts indiscriminately.

Maintain `benchmarks/empirical/OPTIMIZATION_LEDGER.md`: checkpoint SHA (or reference the implementation commit in a subsequent ledger update), hypothesis, affected subsystem, configuration, raw measurements, before/after results, correctness verification, regressions, accepted/rejected status, and next action. A pass is not complete until remotely persisted. No unpushed completed passes.

## 1. Measurement infrastructure

Read every tracked source, benchmark, test and architecture document. Reproduce the existing baseline on the reviewed branch with the supported CPython 3.12 and Zig 0.14.1 configuration initially:

```sh
python benchmarks/run_benchmarks.py
python benchmarks/startup.py
python benchmarks/regions.py
python benchmarks/sequence.py
python benchmarks/warm_load.py
python -m pytest -v
python -m ziglang test native/core_simd.zig
```

Record current SHA, interpreter/compiler versions, CPU/ISA, OS, build flags, affinity, resource limits, dependency versions and cache state. Compare stock CPython, installed but disabled, each tier independently and all tiers combined. Separate cold process startup, cold toolchain, warm toolchain/cold specialization, warm artifact attachment in a NEW process, steady-state dispatch, unsupported workload overhead. Randomize ordering, preserve raw samples, quantify dispersion and regressions.

Fix limitations documented in benchmarks/empirical/README.md: inequivalent Pydantic comparisons, tracemalloc positive snapshot differences mislabeled as allocation events, omitted native allocations, call-count coverage rather than time-weighted coverage. Assert native hits in every accelerated workload, separately count fallback, rejected work and successful attachment. Sequence early-exit benchmark must include first/middle/last/absent matches, dense full scans and stock CPython comparisons. Do not interpret a 9,400x early-exit improvement against previous eager materialization as traversal speedup.

Collect wall/CPU time, peak RSS, native allocated bytes/events where practical, instructions, cycles, branch/cache misses, native disassembly, profiles and flame graphs. Use perf stat/record, objdump, /usr/bin/time -v, allocation instrumentation where available; document unavailable counters and environment constraints. Do not fabricate data. Evaluate scalar calls, nested loops, recursion, short/large sequences, validation, serialization, native-extension-heavy and import-heavy applications, real Ape/Ethereum workflows with pinned dependencies and pyperformance when available. Push baseline before changes.

## 2. P0 — Semantic and memory safety before speed

These are static-review findings/hypotheses at 067b34a; reproduce them and add native-executed tests before declaring a defect fixed.

### 2.1 Mixed integer/float comparisons
Files: tier3/lifter.py, types.py, codegen.py. COMPARE_OP promotes mixed I64/F64 to F64; binary64 cannot represent all I64 exactly. Test all six operators, both operand orders, 2**53 +/- 1, I64 extremes, NaN, +/-infinity and signed zero. Examples: 9007199254740993 == 9007199254740992.0 must be false; 9007199254740993 > 9007199254740992.0 true; 9223372036854775807 < float(2**63) true. Implement exact comparison or conservative exactness guard and fallback. Do not blindly convert both operands to F64.

### 2.2 Borrowed pointers across GIL release
Files: native/kernels.zig, module_core.c, core_simd.zig. za_try_parallel_unhex_batch borrows UTF-8 pointers from mutable input list then releases GIL: retain strong references to all owners until worker completion, or snapshot as necessary. Audit all PyEval_SaveThread paths for reference ownership, mutable backing memory and cancellation. For za_try_buffer_dot_f64, PyBUF_SIMPLE does not prove immutable backing memory, float64 format, native endian, dimensions or strides. Define/validate buffer contract (including any intentional raw bytes API), length, alignment, format and contiguity; retain GIL or snapshot if writes can race. Read-only view does not imply immutable backing storage. ASan/UBSan and concurrent mutation tests.

### 2.3 Descriptor safety
Files: native/module_core.c, schema_engine.zig. py_compile_schema accepts Python-origin descriptors. Validate root, node kinds/flags, direct references, child/field slices, start+count overflow, field node indices, narrowing conversions, allocation-size overflow and recursive structure/depth before publishing immutable arenas. Audit binary descriptors similarly. Malformed input must raise Python exception, never reach unchecked ReleaseFast out-of-bounds traversal. Fuzz direct native APIs in subprocesses.

### 2.4 Cache and dependencies
Files: tier3/compiler.py, pipeline.py, lifter.py, native/eval_hook.c. Capture every assumption at lifting, including scalar globals and builtin identity, function code and globals, closure cell and math attributes. Revalidate before attach after subprocess releases GIL even when manifest_path returns None. Investigate all relevant CPython dictionary watcher events including clone. Cached attachment omits dependency tuples today; only persist when reconstructable and validated or demonstrably dependency-free. Check manifest schema, ABI, config, target and artifact identity. Negative cache only stable rejection categories. Test stale bindings during compile, cache load, concurrent invalidation, missing/corrupt manifest/artifact. Preserve compiler-free valid hits.

### 2.5 Frame lifecycle
Files: native/eval_hook.c: clear_and_pop_frame, can_pop_frame_fast, attach_native/callable, uninstall, code_extra_free, watcher registration and library capsules. Audit eight-element argument guard limits even for direct management APIs, NULL locals, reference ownership, reentrant destructors, recursion, monitoring, tracing, profiling, exceptions, repeated/nested installation, shutdown, concurrent invalidation while native code is in flight, existing PEP 523 hooks. Preserve library lifetime across GIL-free calls; do not silently replace third-party eval hooks. Document/reject unsupported subinterpreters or free-threaded modes rather than assuming process globals are safe. Audit code-extra cycles/retained references and stale state across runtime generations. Commit and push P0 fixes separately.

## 3. PEP 523 cold path and dispatch
File: native/eval_hook.c. CodeExtra embeds 4 PicEntry records, 8 closure guards and multiple counters. Measure sizeof and allocation count for cold, rejected, mono and polymorphic code. Split minimal cold metadata (call count, flags, state, bounded retry) from lazy specialization state. Inline one monomorphic specialization, grow PIC only as needed. Avoid full-size allocations for cold/blacklisted code; benchmark compact state without unsafe pointer tagging.

code_likely_has_loop currently obtains bytecode and scans hardcoded opcodes; use version-correct opcode definitions, cache classification once, delay profiling metadata work where profitable. Consider cheap static rejection for unsupported shapes; do not eliminate dynamic candidates prematurely.

Optimize monomorphic fast path: code metadata -> runtime generation -> environment/argument guard -> direct native entry -> correct frame cleanup. Preserve strong library ownership. Measure instructions, ns/call, branch misses and refcount traffic, including unsupported frames. Configurable telemetry off/counters/sampled timing/detailed; avoid clock_gettime on every default dispatch. Thread-local aggregation only if beneficial and lifecycle-safe.

## 4. Representation-aware PIC and rejection
Files: native/eval_hook.c, tier3/types.py, pipeline.py. LIST_I64/LIST_F64 both map to list; TUPLE_I64/TUPLE_F64 to tuple. Outer type match currently suppresses compilation after native representation guard failure. Introduce structured signature (exact type, representation, relevant shape/environment/config). Avoid scanning whole sequences merely to dispatch. Distinguish native success, Python exception, argument-type mismatch, representation mismatch, value guard/deopt, dependency invalidation, frame-ineligible and unsupported-operation statuses. Bound retries per signature. Separate permanent opcode rejection, observed-type rejection, transient compiler failure, unprofitable candidate, missing compiler and invalidation. Never blacklist entire code merely because one observed signature fails. Test monomorphic/bimorphic/polymorphic/megamorphic behavior, alternating int/float sequences, empty and heterogeneous inputs, cache hit/miss and mutation. Measure PIC ordering and eviction.

## 5. Precise dependency invalidation
File: native/eval_hook.c. Global g_globals_version/g_builtins_version/g_types_version and g_watched_global_keys create collateral invalidation; dependencies_valid traverses tuples/dicts every dispatch. Explore per-namespace epochs, specialization dependency vectors, reverse indices and watcher-driven stale bits. Watchers must avoid arbitrary Python execution, unsafe freed pointers, unnecessary allocation, and handle registration failure/destruction conservatively. Function __code__ replacement and cell mutation may need identity checks; dict watchers alone are insufficient. Test independent modules with same watched keys, custom builtins, closure changes and concurrent invalidation. Measure invalidations avoided, dependency overhead and memory cost.

## 6. Profitability model
Files: eval_hook.c, tier3/pipeline.py, config.py, telemetry.py. Fixed hot_threshold=16, loop_threshold=2, max_compiled_per_process=128 do not account for actual work. Sample cheaply; distinguish cheap loops from expensive regions. Estimate:
```
saving = T_python - T_dispatch - T_unbox - T_native - T_materialize
         - P_deopt * T_deopt
utility = expected_remaining_calls * saving - T_compile - T_attach
```
Only compile when net expected benefit justifies uncertainty. Account for failed compilation and profile costs too. Use distinct admission for precompiled kernels, warm attachments and cold compilation. Signals: bytecode size/loop depth, input cardinality, observed frequency/runtime, prior failure rate, representation conversion, cache availability. Bound compilation time/memory/queue as well as count. Favor time-weighted native coverage and application wall-clock savings. Learn across runs only after local model validated. Benchmark no-benefit workloads and short-lived scripts.

## 7. Cold compilation latency
Files: tier3/compiler.py, codegen.py, pipeline.py. Current standalone shared-library generation costs ~3.4 s in committed manifest benchmark. Profile lift, optimize, match, source generation, serialization, discovery, spawn, Zig frontend/backend, link, publication, dlopen/dlsym and attach. Distinguish empty Zig global cache vs warm.

7.1 Evaluate reusable runtime helper ABI to avoid repeatedly embedding/compiling boilerplate; preserve hot inlining where necessary. Quantify codegen cost and dispatch impact.

7.2 Separate Python specialization, canonical IR, native body and attachment guard identity. Canonicalize irrelevant names/register/block numbering only; preserve constants, dependency semantics and CPU/ABI flags. Share identical bodies across functions without sharing incorrect guards.

7.3 Lookup hierarchy: process-local specialization -> persistent manifest -> verified precompiled kernel -> cached native artifact -> new compilation. Avoid compiler imports/probes on compatible cache hits. Benchmark local memoization and filesystem syscall reductions.

7.4 Experiment with batch compilation of 1/2/4/8/16 independent functions into shared libraries, unique deterministic symbols, shared helper reuse. Measure per-function and end-to-end latency, queue delay, link time, code size, cache granularity, runtime.

7.5 Benchmark supported optimization levels and backend/linker options on representative IR. Explore bounded asynchronous compilation only after synchronous correctness established. Workers use immutable inputs; attach with GIL and revalidation; bound workers, RSS, queue, shutdown, avoid duplicate compilation. Do not implement a separate machine code backend without substantial evidence.

## 8. Structural precompiled kernel registry
File: tier3/kernel_matcher.py. Current matcher recognizes one complete LIST_I64 -> seq_sum_i64 shape. Expand exact structural matching over verified IR into reusable kernel families: integer reductions, min/max, predicate counts, membership/early exit, dot, affine maps, filtered sums, byte histograms, ASCII/hex operations, fixed-width binary field extraction. Validate entire reachable computation and all input/output/overflow/order/exception/effect/dependency/GIL contracts; never match a mere subsequence or package name. No naive float sum replacing CPython compensated summation or reordered reductions. Investigate direct C-ABI native entry instead of attach_callable + PyObject_Vectorcall. Quantify formerly compiled functions served by zero-compile kernels.

## 9. Verified IR and optimization
Files: tier3/ir.py, lifter.py, optimizer.py. Current typed registers and mutable local slots have only fusion, constant folding, DCE and stream selection. Add lightweight verifier for register definitions, types, slot initialization, reachability, dominance, terminators, CFG targets, return types and ownership/escape assumptions. Central operand metadata distinguishes register IDs from slots/constants. Define effect classification PURE, MAY_DEOPT, MAY_RAISE, READ_PYTHON, WRITE_PYTHON, ALLOCATE, READ_MUTABLE_MEMORY, WRITE_MUTABLE_MEMORY. Respect effects in every pass. Checked operations can raise or deopt even if result unused.

Implement measured sequence: reachability, propagation, branch simplification, dead blocks, def-use DCE, copy propagation, redundant slot loads/stores, loop invariant analysis, range analysis, guard elimination. Add dominator/natural-loop analysis as needed. Convert appropriate slots to SSA/phi only when beneficial; no wholesale rewrite for purity. Inspect assembly to avoid duplicating LLVM effectively.

## 10. Structured CFG lowering
File: tier3/codegen.py. _emit_body_switch lowers CFG via labeled switch. Inspect assembly; LLVM may already remove dispatch. Prototype structured Zig straight-line/if-else/natural/nested loop lowering for reducible CFG, retain switch fallback. Use interval/range and induction analysis to eliminate provably redundant bounds guards (e.g. range(len(xs))). Remove arithmetic overflow guards only with proof of all intermediate ranges. Preserve Python exceptions, operation ordering and fallback semantics. Compare native instructions, vectorization, compile time and wall time.

## 11. Adaptive sequence representation
Files: tier3/types.py, optimizer.py, codegen.py. Current _stream_sequence_inputs selects one iterator region <=64 ops without certain indexing/sum/range operations; dense path uses 512-element stack or heap per argument. Evaluate BOXED_STREAM, DENSE_STACK, DENSE_HEAP, BORROWED_IMMUTABLE_BUFFER and CHUNKED_NATIVE_BUFFER based on passes, cardinality, early exit probability, random access, arithmetic intensity, GIL benefit, mutation/ownership. Avoid list-slice allocations in type observation; exact element validation where necessary but never scan unused suffixes on early exit. Explore version-specific fast exact-int/float unboxing helpers, bounded stack/scratch, chunked unboxing and SIMD alignment. Private CPython APIs belong in version-specific adapter, not abi3 core. No persistent unboxed mutable-list cache without valid invalidation. Test 0..1e6 elements, mixed/overflow elements before/after consumed prefix, aliases, repeated calls, mutable inputs. Compare full reduction and early-exit costs against CPython.

## 12. Native-to-native regions and inlining
File: tier3/lifter.py. _inline_leaf currently <=4 inline calls, <=96 bytecode bytes, single block, no names/closures/cellvars/exception table/kwonly, numeric scalar args/results. Use cost-based policy, not merely raising limits. Stage: safe scalar ops -> branching leaves/multiple returns -> guarded immutable constants -> nested bounded inlining -> compatible native-to-native calls. Consider callee size, frequency, caller loop depth, eliminated transitions, growth, guards and recursion. Clone/remap registers/slots/blocks and return merges, merge dependencies/effects. Separate Python entry wrapper from internal native function ABI. Unbox once, stay native across helper calls/reductions, materialize once. Preserve recursion, exception and observation semantics. Define ownership/deopt/invalidation before linking calls. Test helper rebinding/code replacement/closure mutation and cross-module calls.

## 13. Tier 2 schema execution plans
Files: tier2/descriptors.py, jsonschema_hook.py, pydantic_hook.py, native/schema_engine.zig, module_core.c. Preserve recursive NodeKind interpreter as fallback. Evaluate compact linear specialized schema plans for fixed-shape objects, homogeneous primitive arrays, flat records, repeated nested schemas, validation-only. Example CHECK_EXACT_DICT, LOAD_REQUIRED_FIELD, CHECK_I64, CHECK_BOUNDS, LOAD_OPTIONAL_FIELD, CHECK_ASCII, CHECK_LIST_ELEMENTS, RETURN_SUCCESS. Compare against recursive dispatch; separate validation from construction and reuse safe immutable compiled plans.

JSON Schema _get_checker deepcopies schema and compares live vs snapshot on hits; retains validator strongly and clears whole cache at limit. Profile by size/frequency. Identity-only replacement is unsafe for nested mutation. Explore immutable schema/dependency snapshots/partial revalidation only where justified; retain full check or fallback otherwise. Guard actual validator keyword-handler identities, custom type checkers, draft differences and nested mutation. Never accept invalid input. Conservative fallback allowed. Use bounded LRU/other eviction and weakrefs only if supported; measure churn and retained memory. Pydantic override remains opt-in for ordinary Rust-fast single-object models. Prioritize equivalent batch validation, fused aggregation, deferred construction and binary-to-schema pipeline.

## 14. Tier 1 wrapper overhead
Files: tier1/registry.py, builtin_kernels.py, native/module_core.c, kernels.zig. Profile functools.wraps + *args/**kwargs packing, guard callbacks, sentinel, counters and fallback. Prototype native vectorcall dispatcher for valuable kernels; preserve keyword/arity semantics, introspection, original fallback, monkey-patching and safe uninstall. Do not wrap already fast C functions where overhead dominates. Native composition should eliminate intermediates, not just call sequence of boxed functions. Integrate Tier 1 structural kernels into Tier 3. Audit tier isolation (Tier 2 activates registry import hook even when Tier 1 disabled).

## 15. Native machine-level kernels
Files: native/core_simd.zig, kernels.zig, schema_engine.zig. Inspect generated assembly of unhex, hexEncode, isAscii, countByte, xorRepeating, byteFrequency, sumI64Checked, dotI64Checked, dotF64Exact, binary field parsing. Benchmark scalar, autovectorized, explicit vectors: SIMD nibble/ASCII classification, hex, comparisons, bulk endian conversion, histograms, batch parsing, scratch elimination. Preserve overflow and FP accumulation order; multiple accumulators only if semantics permit. Investigate O(1) exact-ASCII metadata in version-specific CPython helper rather than repeated Tier 3 byte scanning. CPU-feature-aware variants baseline/AVX2/AVX-512/NEON as appropriate, runtime checks and cache identities, portable fallback. Do not infer emitted SIMD; inspect machine code.

## 16. Parallel/GIL economics
Files: core_simd.zig, kernels.zig, tier3/optimizer.py, codegen.py. Existing GIL threshold uses sequence length or arbitrary I64 arguments as work proxy. Derive estimates from loop bounds/kernel operation cost. Measure GIL release/acquire, pool dispatch, bytes/worker, affinity, oversubscription, existing pools. Audit thread pool lifetime, per-worker-count pools, bound reuse. Every borrowed pointer valid and race-free across GIL release. Dedicated multicore tests when available; distinguish constrained containers. No parallelization with observable order dependencies.

## 17. Artifact integrity and cache lifecycle
Files: compiler.py, pipeline.py, eval_hook.c. Replace manual version strings with deterministic fingerprints of lifter/optimizer/codegen/native helpers/entry ABI/CPython ABI/Zig version/optimization mode/CPU features/config. Compute once per appropriate lifecycle, not whole-tree hashing per hit. Coordinate manifest/artifact eviction and size accounting; handle missing/orphan/corrupt files, crash/interrupted publication, concurrent processes and eviction/load races. Current striped fcntl locks may serialize unrelated compilations and are nonportable. Measure contention, adopt bounded per-artifact/platform-appropriate locking if justified. Validate paths, ownership/private cache permissions, trust model; hashes alone do not protect against an adversary controlling the whole cache. No untrusted native load. Preserve compiler-free compatible execution.

## 18. Real-world coverage
Files: lifter.py, types.py, optimizer.py. Rejection census by module, qualname, bytecode offset/opcode, signature, category, observed calls, sampled runtime. Rank by lost application time. Prioritize measured barriers among range args, empty containers, mixed numeric types, guarded dict/attribute access, strings, generator reductions, nested control flow, keyword-only args, stable helper calls, arbitrary precision. Consider wider native integers or exact helpers before independent bigint runtime. Preserve conservative fallback. Use Ape/Ethereum as demanding unmodified proving ground, not hardcoded special case. Compare optimized native dependencies before substituting; cryptography requires known-answer tests, interoperable established algorithms and appropriate side-channel properties.

## 19. Packaging/ABI
Files: native/build_native.py, module_core.c, native_loader.py, pyproject.toml. Package advertises >=3.10, core declares Py_LIMITED_API 0x030B0000. Verify actual minimum supported version, ABI symbols and wheel tags; filename .abi3.so alone is not evidence. Check clean wheel installs, missing native core/hook/compiler and compiler-free cache cases. Avoid imports for disabled tiers; avoid sys.path pollution where possible. Keep CPython 3.12 hook supported initially; version-specific adapters only when justified. Correct stale docs (current branch already has bounded leaf inlining and sequence streaming).

## 20. Acceptance criteria
Aspirations, not claimed results:
- Unsupported-frame overhead approaches measurement noise; >=30% fewer instructions in monomorphic native dispatch where achievable.
- Substantially smaller cold metadata; less retained native memory.
- Eligible local warm attachment median <50 us; investigate <500 ms cold specialization with warm toolchain.
- Increased zero-compilation kernel coverage and time-weighted native coverage.
- Reduced sequence and schema allocations; better startup than measured current branch.
- Positive whole-application wall-time gain, quantify worst regressions; no unsupported workload slowdown without explicit tradeoff.
- Zero semantic/memory safety failures; zero unpushed completed passes.

Every accepted change: differential result/exception parity, native-hit evidence where eligible, raw before/after data, resource use, regressions, exact commit and repro commands. Include ASan/UBSan where supported, reference-count stress, concurrency, overflow, NaN, signed zero, recursion, exceptions, mutation, subclasses, aliasing, identity, destructor observability, tracing/monitoring, cache corruption and direct native API fuzzing. Never restart after observable side effects. Report skips and unavailable instrumentation.

## 21. Research frontier
Only after measured opportunities: persistent PGO, larger native regions, shared Tier 1/2/3 contracts, guarded native call graphs, adaptive recompilation, explicit deopt state maps, OSR. PEP 523 alone cannot replace an arbitrarily already-executing frame; do not claim next-call JIT is OSR. No CPython fork or second compiler architecture without demonstrated compelling benefit and explicit tradeoff. Compare relevant stock CPython, PyPy, Numba, Cython, mypyc, Nuitka workloads fairly; label source changes/interpreter differences.

## 22. Execution and final checkpoint
Initial order (re-rank by profiling): measurement integrity -> P0 safety -> cold metadata/dispatch -> PIC -> dependencies -> profitability -> precompiled structural kernels -> compiler latency -> adaptive sequences -> IR/CFG -> interprocedural -> schema -> SIMD/parallel -> cache/packaging -> application-level verification.

For each pass: profile, hypothesize, minimally implement, verify native execution, differential test, benchmark, inspect regressions, commit, push, verify remote, update ledger, repeat. Reject unjustified complexity. If blocked by environment, document it and proceed to other feasible measured work. Do not stop at a roadmap.

Final deliverables: validated implementation, all remote checkpoint SHAs, raw baseline/final measurements, correctness tests, coverage/rejection reports, updated compatibility/architecture docs, ranked ledger of accepted/rejected experiments, remaining bottlenecks, reproduction commands and verified remote HEAD.

**Temporary-file cleanup:** Only when the optimization campaign is complete and final validation/benchmarking is recorded, remove this root AGENTS.md with git rm AGENTS.md, commit the cleanup (alongside final ledger/documentation if appropriate), push and verify the remote branch contains the final commit and the file is absent. Do not remove it merely because a single pass finished or a session is ending. Do not remove permanent tests, results or ledger. If interrupted, push progress and leave these instructions in place for the next agent.

## Final commandment
Make every allocation justify its existence. Make every guard prove its necessity. Make every compilation earn back its cost. Make every interpreter transition disappear where semantics permit. Measure the instructions, memory and time. Preserve Python. Ascend beyond its overhead. Push every victory to the remote repository.
